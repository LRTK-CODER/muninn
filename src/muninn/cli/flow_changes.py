from collections import Counter

import typer
from pydantic import ValidationError

from muninn.core.flow import Flow, flow_differences, flow_digest, rerun_flow
from muninn.core.models import Run
from muninn.core.ports import RunStore

NOT_COMPARABLE = "the stored flow cannot be compared and its hash differs"


def stored_flow(store: RunStore, run: Run) -> Flow | None:
    try:
        return Flow.model_validate_json(store.read_flow(run.id))
    except (OSError, ValidationError):
        return None


def flow_changes(
    store: RunStore, sources: list[Run], flow: Flow, from_node: str
) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    ids = [node.id for node in flow.nodes]
    if from_node not in ids:
        return [], []
    index = ids.index(from_node)
    digest = flow_digest(flow)
    applied: Counter[str] = Counter()
    kept: Counter[str] = Counter()
    for source in sources:
        saved = stored_flow(store, source)
        if saved is None:
            if source.flow_sha256 != digest:
                applied[NOT_COMPARABLE] += 1
            continue
        ran = rerun_flow(saved, flow, index)
        applied.update(dict.fromkeys(flow_differences(saved, ran), 1))
        kept.update(dict.fromkeys(flow_differences(ran, flow), 1))
    return list(applied.items()), list(kept.items())


def echo_flow_changes(store: RunStore, sources: list[Run], flow: Flow, from_node: str) -> None:
    applied, kept = flow_changes(store, sources, flow, from_node)
    many = len(sources) > 1
    if applied:
        used = "the source runs used" if many else f"run {sources[0].id} used"
        typer.echo(f"Flow {flow.name!r} differs from the flow {used}:", err=True)
        _echo_counts(applied, len(sources))
    if kept:
        results = "the source runs" if many else "the source run"
        typer.echo(
            f"Not applied, because the nodes before {from_node!r} keep the results of {results}:",
            err=True,
        )
        _echo_counts(kept, len(sources))


def _echo_counts(changes: list[tuple[str, int]], total: int) -> None:
    for change, count in changes:
        suffix = f" ({count} of {total} source runs)" if total > 1 else ""
        typer.echo(f"  {change}{suffix}", err=True)
