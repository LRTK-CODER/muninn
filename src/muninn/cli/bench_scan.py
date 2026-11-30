from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from time import sleep

import typer
from rich.console import Console
from rich.table import Table

from benchmarks.scoring.runs import human_nodes
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.flow_changes import stored_flow
from muninn.cli.run import open_engine
from muninn.core.errors import FlowLoadError, RunNotFoundError, RunNotResumableError
from muninn.core.flow import Flow, flow_digest, rerun_flow
from muninn.core.models import Project, Run, RunStatus, chat_mark
from muninn.core.results import holds_kept_result
from muninn.core.spend import capped_provider
from muninn.flow.ports import ModelProvider, RunEvent, UsageLimitReached

WAIT_SECONDS = 20 * 60
MAX_RESUMES = 12
INTERRUPTED = "interrupted"


class ScanAction(StrEnum):
    START = "started"
    RERUN = "rerun"
    RESUME = "resumed"
    DONE = "already scanned"
    OTHER_VERSION = "only runs of another flow version"
    HELD = "running elsewhere"


class ScanResult(StrEnum):
    SUCCEEDED = "succeeded"
    SKIPPED = "skipped"
    BUSY = "busy"
    FAILED = "failed"
    STOPPED = "stopped"
    INTERRUPTED = "interrupted"
    NOT_FETCHED = "not fetched"
    NO_PROJECT = "no project"
    NO_BASE_RUNS = "no base runs"


HALTS = frozenset({ScanResult.STOPPED, ScanResult.INTERRUPTED})
PASSES = frozenset(
    {ScanResult.SUCCEEDED, ScanResult.SKIPPED, ScanResult.NO_PROJECT, ScanResult.NO_BASE_RUNS}
)
SKIPS = {ScanAction.DONE: ScanResult.SKIPPED, ScanAction.HELD: ScanResult.BUSY}


@dataclass(frozen=True, slots=True, kw_only=True)
class ScanSetup:
    store: LocalRunStore
    provider: ModelProvider
    flow: Flow
    again: bool
    label: str | None = None
    base: str | None = None
    rerun_from: str | None = None

    def versions(self, name: str) -> frozenset[str]:
        if self.rerun_from is None:
            return frozenset({flow_digest(self.flow)})
        index = [node.id for node in self.flow.nodes].index(self.rerun_from)
        saved = (stored_flow(self.store, run) for run in base_runs(self, name))
        return frozenset(flow_digest(rerun_flow(was, self.flow, index)) for was in saved if was)


class LabelClashError(Exception):
    pass


class LimitWatch:
    """Learns from the engine when the usage limit that just stopped a run lets access come back."""

    def __init__(self) -> None:
        self.resets_at: datetime | None = None

    def __call__(self, event: RunEvent) -> None:
        if isinstance(event, UsageLimitReached):
            self.resets_at = event.resets_at


@dataclass(frozen=True, slots=True)
class CaseScan:
    case_id: str
    result: ScanResult
    run_id: str | None = None
    action: ScanAction | None = None


def choose_action(
    runs: list[Run], *, held: bool, again: bool, target: int = 1, labeled: bool = False
) -> ScanAction:
    newest = runs[-1] if runs else None
    if newest is None or again:
        return ScanAction.START
    if newest.status is RunStatus.RUNNING:
        return ScanAction.HELD if held else ScanAction.RESUME
    if labeled and _succeeded(runs) >= target:
        return ScanAction.DONE
    if newest.status is RunStatus.SUCCEEDED:
        return ScanAction.DONE if _succeeded(runs) >= target else ScanAction.START
    return ScanAction.RESUME


def _succeeded(runs: list[Run]) -> int:
    return sum(run.status is RunStatus.SUCCEEDED for run in runs)


def _is_chat_run(store: LocalRunStore, run: Run) -> bool:
    return chat_mark(run) is not None or bool(human_nodes(store, run.id))


def project_runs(setup: ScanSetup, name: str) -> list[Run]:
    versions = setup.versions(name)
    return [
        run
        for run in setup.store.list_runs(name)
        if run.flow_name == setup.flow.name
        and (setup.label is None or run.note == setup.label)
        and run.flow_sha256 in versions
        and not _is_chat_run(setup.store, run)
    ]


def scan_project(setup: ScanSetup, project: Project, target: int = 1) -> list[CaseScan]:
    scans: list[CaseScan] = []
    while True:
        scans.append(_scan_once(setup, project, target, again=setup.again and not scans))
        if (
            scans[-1].result is not ScanResult.SUCCEEDED
            or _succeeded(project_runs(setup, project.name)) >= target
        ):
            return scans


def _scan_once(setup: ScanSetup, project: Project, target: int, *, again: bool) -> CaseScan:
    store, provider, flow = setup.store, setup.provider, setup.flow
    name = project.name
    runs = project_runs(setup, name)
    newest = runs[-1] if runs else None
    held = newest is not None and store.is_run_held(newest)
    action = choose_action(
        runs, held=held, again=again, target=target, labeled=setup.label is not None
    )
    if action in SKIPS:
        shown = newest
        if action is ScanAction.DONE and setup.label is not None:
            shown = [run for run in runs if run.status is RunStatus.SUCCEEDED][target - 1]
        return CaseScan(name, SKIPS[action], shown.id if shown else None, action)
    if action is ScanAction.START and not runs and setup.label is None and not again:
        other = next(
            (
                run
                for run in reversed(store.list_runs(name))
                if run.flow_name == flow.name and not _is_chat_run(store, run)
            ),
            None,
        )
        if other is not None:
            return CaseScan(name, ScanResult.SKIPPED, other.id, ScanAction.OTHER_VERSION)
    if action is ScanAction.START and setup.rerun_from is not None:
        action = ScanAction.RERUN
    if action in (ScanAction.START, ScanAction.RERUN):
        check_label(setup)
    previous = newest.id if newest else None

    limits = LimitWatch()

    def begin() -> Run:
        if action is ScanAction.RERUN:
            return _rerun(setup, name, runs, setup.rerun_from or "", limits)
        if action is ScanAction.START or newest is None:
            with open_engine(store, provider, watch=limits) as engine:
                return engine.start(project, flow, setup.label)
        return _resume(store, provider, newest.id, limits)

    return advance(store, provider, name, action, previous, begin, limits)


def advance(  # noqa: PLR0913
    store: LocalRunStore,
    provider: ModelProvider,
    name: str,
    action: ScanAction,
    previous: str | None,
    begin: Callable[[], Run],
    limits: LimitWatch,
) -> CaseScan:
    try:
        run = begin()
        for waited in range(1, MAX_RESUMES + 1):
            if run.status is not RunStatus.STOPPED or run.stop_reason == INTERRUPTED:
                break
            if _stopped_by_cap(name, run):
                break
            if _kept_result(store, run):
                typer.echo(
                    f"{name}: run {run.id} was stopped and its audit kept its result, so it "
                    "cannot be resumed. The scan stops here; --again starts a new run.",
                    err=True,
                )
                break
            waits_left = MAX_RESUMES - waited + 1
            reset = limits.resets_at
            if reset is not None and reset > utcnow() + timedelta(
                seconds=waits_left * WAIT_SECONDS
            ):
                typer.echo(
                    f"{name}: {run.stop_reason}. Access comes back later than the scan would "
                    "wait. The scan stops here; scan again after that time.",
                    err=True,
                )
                break
            typer.echo(
                f"{name}: usage limit, waiting {WAIT_SECONDS // 60} minutes "
                f"({waited}/{MAX_RESUMES})",
                err=True,
            )
            try:
                sleep(WAIT_SECONDS)
            except KeyboardInterrupt:
                return CaseScan(name, ScanResult.INTERRUPTED, run.id, action)
            run = store.get_run(run.id)
            after = choose_action([run], held=store.is_run_held(run), again=False)
            if after in SKIPS:
                return CaseScan(
                    name, _result(run) if after is ScanAction.DONE else SKIPS[after], run.id, action
                )
            limits.resets_at = None
            run = _resume(store, provider, run.id, limits)
        else:
            _stopped_by_cap(name, run)
    except (FlowLoadError, RunNotFoundError, RunNotResumableError) as error:
        typer.echo(f"{name}: {error}", err=True)
        return CaseScan(name, ScanResult.FAILED, previous, action)
    return CaseScan(name, _result(run), run.id, action)


def utcnow() -> datetime:
    return datetime.now(UTC)


def _kept_result(store: LocalRunStore, run: Run) -> bool:
    return any(
        holds_kept_result(row.status, store.read_node_result(run.id, row.node_id))
        for row in store.list_node_runs(run.id)
    )


def _stopped_by_cap(name: str, run: Run) -> bool:
    capped = capped_provider(run.stop_reason) if run.status is RunStatus.STOPPED else None
    if capped is not None:
        typer.echo(
            f"{name}: {run.stop_reason}. The scan stops here. Raise the cap with "
            f"`muninn spend cap {capped} <dollars>` and scan again.",
            err=True,
        )
    return capped is not None


def base_runs(setup: ScanSetup, name: str) -> list[Run]:
    return [
        run
        for run in setup.store.list_runs(name)
        if run.note == setup.base and run.status is RunStatus.SUCCEEDED
    ]


def pending_sources(setup: ScanSetup, name: str) -> list[Run]:
    return base_runs(setup, name)[_succeeded(project_runs(setup, name)) :]


def check_label(setup: ScanSetup) -> None:
    if setup.label is None:
        return
    versions: dict[str, frozenset[str]] = {}
    clashing = sorted(
        {
            run.project
            for run in setup.store.list_runs()
            if run.flow_name == setup.flow.name
            and run.note == setup.label
            and run.flow_sha256 not in versions.setdefault(run.project, setup.versions(run.project))
        }
    )
    if clashing:
        raise LabelClashError(
            f"label {setup.label!r} holds runs of another version of flow {setup.flow.name!r}: "
            f"{', '.join(clashing)}. Use another label, or pass the flow those runs used with "
            "--flow."
        )


def _rerun(setup: ScanSetup, name: str, runs: list[Run], node: str, limits: LimitWatch) -> Run:
    source = base_runs(setup, name)[_succeeded(runs)]
    with open_engine(setup.store, setup.provider, watch=limits) as engine:
        return engine.rerun(source.id, setup.flow, node, setup.label)


def _resume(store: LocalRunStore, provider: ModelProvider, run_id: str, limits: LimitWatch) -> Run:
    with open_engine(store, provider, watch=limits) as engine:
        return engine.resume(run_id)


def _result(run: Run) -> ScanResult:
    if run.status is RunStatus.SUCCEEDED:
        return ScanResult.SUCCEEDED
    if run.status is RunStatus.FAILED:
        return ScanResult.FAILED
    return ScanResult.INTERRUPTED if run.stop_reason == INTERRUPTED else ScanResult.STOPPED


def succeeded_runs(setup: ScanSetup, case_ids: list[str]) -> dict[str, int]:
    return {case_id: _succeeded(project_runs(setup, case_id)) for case_id in case_ids}


def print_scans(
    scans: list[CaseScan],
    done: dict[str, int] | None = None,
    target: int | Mapping[str, int] = 1,
) -> None:
    table = Table("Case", "Run", "Action", "Result")
    table.columns[1].overflow = "fold"
    for scan in scans:
        table.add_row(scan.case_id, scan.run_id or "-", scan.action or "-", scan.result)
    console = Console()
    console.print(table)
    if done is not None:
        totals = Table("Case", "Succeeded runs")
        for case_id, count in done.items():
            wanted = target if isinstance(target, int) else target[case_id]
            totals.add_row(case_id, f"{count}/{wanted}")
        console.print(totals)
    other = sum(scan.action is ScanAction.OTHER_VERSION for scan in scans)
    if other:
        one = other == 1
        typer.echo(
            f"{other} {'case has' if one else 'cases have'} only runs of another flow version "
            f"and {'was' if one else 'were'} skipped. --again scans {'it' if one else 'them'} "
            "with the current flow.",
            err=True,
        )
