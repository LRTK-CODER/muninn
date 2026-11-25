from collections.abc import Callable
from dataclasses import dataclass

from benchmarks.scoring.answers import Case
from benchmarks.scoring.authorization import AuthorizationCase
from benchmarks.scoring.vulnerabilities import VulnerabilityCase
from muninn.core.models import ChatKind, Run, RunStatus, chat_mark
from muninn.core.ports import RunStore
from muninn.core.results import EndpointAuth, EndpointControls, Findings, NodeResult


class RunNotScorableError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class SkippedRun:
    run_id: str
    reason: str


@dataclass(frozen=True, slots=True)
class ScorableRun:
    run: Run
    result: EndpointAuth


@dataclass(frozen=True, slots=True)
class ScorableFindingsRun:
    run: Run
    result: Findings


@dataclass(frozen=True, slots=True)
class ScorableControlsRun:
    run: Run
    result: EndpointControls


def _last_result[R: NodeResult](store: RunStore, run_id: str, schema: type[R]) -> R:
    for node in reversed(store.list_node_runs(run_id)):
        data = store.read_node_result(run_id, node.node_id)
        if data is None or data.get("schema") != schema.schema_id():
            continue
        try:
            return schema.from_json(data)
        except ValueError as error:
            raise RunNotScorableError(
                f"node {node.node_id!r} of run {run_id} has an invalid result: {error}"
            ) from error
    raise RunNotScorableError(f"run {run_id} has no {schema.schema_id()} result")


def scorable_result(store: RunStore, run_id: str) -> EndpointAuth:
    """The result of the last node, in flow order, that reports endpoint authentication."""
    return _last_result(store, run_id, EndpointAuth)


def scorable_findings(store: RunStore, run_id: str) -> Findings:
    """The result of the last node, in flow order, that reports vulnerabilities."""
    return _last_result(store, run_id, Findings)


def scorable_controls(store: RunStore, run_id: str) -> EndpointControls:
    """The result of the last node, in flow order, that holds the controls table."""
    return _last_result(store, run_id, EndpointControls)


def human_nodes(store: RunStore, run_id: str) -> list[str]:
    """Nodes whose conversation holds a line written by a person."""
    return [
        node.node_id
        for node in store.list_node_runs(run_id)
        if any(m.get("role") == "user" for m in store.read_messages(run_id, node.node_id))
    ]


def _check_finished(store: RunStore, run: Run) -> None:
    if run.status is RunStatus.RUNNING:
        raise RunNotScorableError(f"run {run.id} is still running")
    if (mark := chat_mark(run)) is not None:
        what = "an update to" if mark.kind is ChatKind.UPDATE else "a question to"
        raise RunNotScorableError(
            f"run {run.id} is {what} node {mark.node_id!r} of run {mark.source_run_id}, "
            "so it is left out"
        )
    touched = human_nodes(store, run.id)
    if touched:
        raise RunNotScorableError(
            f"run {run.id} has a human message in {', '.join(touched)}, so it is left out"
        )


def check_scorable(store: RunStore, run: Run) -> ScorableRun:
    _check_finished(store, run)
    return ScorableRun(run, scorable_result(store, run.id))


def check_scorable_findings(store: RunStore, run: Run) -> ScorableFindingsRun:
    _check_finished(store, run)
    return ScorableFindingsRun(run, scorable_findings(store, run.id))


def check_scorable_controls(store: RunStore, run: Run) -> ScorableControlsRun:
    _check_finished(store, run)
    return ScorableControlsRun(run, scorable_controls(store, run.id))


def _latest[S](
    store: RunStore, project: str, check: Callable[[RunStore, Run], S]
) -> tuple[S | None, list[SkippedRun]]:
    skipped: list[SkippedRun] = []
    for run in reversed(store.list_runs(project)):
        try:
            found = check(store, run)
        except RunNotScorableError as error:
            skipped.append(SkippedRun(run.id, str(error)))
        else:
            return found, skipped
    return None, skipped


def latest_scorable_run(store: RunStore, case: Case) -> tuple[ScorableRun | None, list[SkippedRun]]:
    return _latest(store, case.id, check_scorable)


def latest_scorable_findings_run(
    store: RunStore, case: VulnerabilityCase
) -> tuple[ScorableFindingsRun | None, list[SkippedRun]]:
    """The newest run of the project that is finished, has no human message, and found things."""
    return _latest(store, case.id, check_scorable_findings)


def latest_scorable_controls_run(
    store: RunStore, case: AuthorizationCase
) -> tuple[ScorableControlsRun | None, list[SkippedRun]]:
    """The newest run of the project that is finished, has no human message, and has controls."""
    return _latest(store, case.id, check_scorable_controls)
