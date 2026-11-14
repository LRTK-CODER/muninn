from dataclasses import dataclass

from benchmarks.scoring.answers import Case
from muninn.core.models import Run, RunStatus
from muninn.core.ports import RunStore
from muninn.core.results import EndpointAuth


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


def scorable_result(store: RunStore, run_id: str) -> EndpointAuth:
    """The result of the last node, in flow order, that reports endpoint authentication."""
    for node in reversed(store.list_node_runs(run_id)):
        data = store.read_node_result(run_id, node.node_id)
        if data is None or data.get("schema") != EndpointAuth.schema_id():
            continue
        try:
            return EndpointAuth.from_json(data)
        except ValueError as error:
            raise RunNotScorableError(
                f"node {node.node_id!r} of run {run_id} has an invalid result: {error}"
            ) from error
    raise RunNotScorableError(f"run {run_id} has no {EndpointAuth.schema_id()} result")


def human_nodes(store: RunStore, run_id: str) -> list[str]:
    """Nodes whose conversation holds a line written by a person."""
    return [
        node.node_id
        for node in store.list_node_runs(run_id)
        if any(m.get("role") == "user" for m in store.read_messages(run_id, node.node_id))
    ]


def check_scorable(store: RunStore, run: Run) -> ScorableRun:
    if run.status is RunStatus.RUNNING:
        raise RunNotScorableError(f"run {run.id} is still running")
    touched = human_nodes(store, run.id)
    if touched:
        raise RunNotScorableError(
            f"run {run.id} has a human message in {', '.join(touched)}, so it is left out"
        )
    return ScorableRun(run, scorable_result(store, run.id))


def latest_scorable_run(store: RunStore, case: Case) -> tuple[ScorableRun | None, list[SkippedRun]]:
    skipped: list[SkippedRun] = []
    for run in reversed(store.list_runs(case.id)):
        try:
            found = check_scorable(store, run)
        except RunNotScorableError as error:
            skipped.append(SkippedRun(run.id, str(error)))
        else:
            return found, skipped
    return None, skipped
