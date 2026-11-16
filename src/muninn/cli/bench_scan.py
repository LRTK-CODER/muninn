from dataclasses import dataclass
from enum import StrEnum
from time import sleep

import typer
from rich.console import Console
from rich.table import Table

from muninn.adapters.run_store import LocalRunStore
from muninn.cli.run import open_engine
from muninn.core.errors import RunNotFoundError, RunNotResumableError
from muninn.core.flow import Flow
from muninn.core.models import Project, Run, RunStatus
from muninn.flow.ports import ModelProvider

WAIT_SECONDS = 20 * 60
MAX_RESUMES = 12
INTERRUPTED = "interrupted"


class ScanAction(StrEnum):
    START = "started"
    RESUME = "resumed"
    DONE = "already scanned"
    HELD = "running elsewhere"


class ScanResult(StrEnum):
    SUCCEEDED = "succeeded"
    SKIPPED = "skipped"
    BUSY = "busy"
    FAILED = "failed"
    STOPPED = "stopped"
    INTERRUPTED = "interrupted"
    NOT_FETCHED = "not fetched"


HALTS = frozenset({ScanResult.STOPPED, ScanResult.INTERRUPTED})
PASSES = frozenset({ScanResult.SUCCEEDED, ScanResult.SKIPPED})
AFTER_STATUS = {
    RunStatus.SUCCEEDED: ScanAction.DONE,
    RunStatus.STOPPED: ScanAction.RESUME,
    RunStatus.FAILED: ScanAction.RESUME,
}
SKIPS = {ScanAction.DONE: ScanResult.SKIPPED, ScanAction.HELD: ScanResult.BUSY}


@dataclass(frozen=True, slots=True, kw_only=True)
class ScanSetup:
    store: LocalRunStore
    provider: ModelProvider
    flow: Flow
    again: bool


@dataclass(frozen=True, slots=True)
class CaseScan:
    case_id: str
    result: ScanResult
    run_id: str | None = None
    action: ScanAction | None = None


def choose_action(newest: Run | None, *, held: bool, again: bool) -> ScanAction:
    if newest is None or again:
        return ScanAction.START
    if newest.status is RunStatus.RUNNING:
        return ScanAction.HELD if held else ScanAction.RESUME
    return AFTER_STATUS[newest.status]


def scan_project(setup: ScanSetup, project: Project) -> CaseScan:
    store, provider, flow = setup.store, setup.provider, setup.flow
    name = project.name
    runs = [run for run in store.list_runs(name) if run.flow_name == flow.name]
    newest = runs[-1] if runs else None
    held = newest is not None and store.is_run_held(newest)
    action = choose_action(newest, held=held, again=setup.again)
    if action in SKIPS:
        return CaseScan(name, SKIPS[action], newest.id if newest else None, action)
    try:
        if action is ScanAction.START or newest is None:
            with open_engine(store, provider) as engine:
                run = engine.start(project, flow)
        else:
            run = _resume(store, provider, newest.id)
        for waited in range(1, MAX_RESUMES + 1):
            if run.status is not RunStatus.STOPPED or run.stop_reason == INTERRUPTED:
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
            after = choose_action(run, held=store.is_run_held(run), again=False)
            if after in SKIPS:
                return CaseScan(
                    name, _result(run) if after is ScanAction.DONE else SKIPS[after], run.id, action
                )
            run = _resume(store, provider, run.id)
    except (RunNotFoundError, RunNotResumableError) as error:
        typer.echo(f"{name}: {error}", err=True)
        return CaseScan(name, ScanResult.FAILED, newest.id if newest else None, action)
    return CaseScan(name, _result(run), run.id, action)


def _resume(store: LocalRunStore, provider: ModelProvider, run_id: str) -> Run:
    with open_engine(store, provider) as engine:
        return engine.resume(run_id)


def _result(run: Run) -> ScanResult:
    if run.status is RunStatus.SUCCEEDED:
        return ScanResult.SUCCEEDED
    if run.status is RunStatus.FAILED:
        return ScanResult.FAILED
    return ScanResult.INTERRUPTED if run.stop_reason == INTERRUPTED else ScanResult.STOPPED


def print_scans(scans: list[CaseScan]) -> None:
    table = Table("Case", "Run", "Action", "Result")
    table.columns[1].overflow = "fold"
    for scan in scans:
        table.add_row(scan.case_id, scan.run_id or "-", scan.action or "-", scan.result)
    Console().print(table)
