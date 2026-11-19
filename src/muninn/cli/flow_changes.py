from collections import Counter

import typer
from pydantic import ValidationError

from muninn.core.flow import Flow, flow_differences, flow_digest
from muninn.core.models import Run
from muninn.core.ports import RunStore

NOT_COMPARABLE = "the stored flow cannot be compared and its hash differs"


def flow_changes(store: RunStore, sources: list[Run], flow: Flow) -> list[tuple[str, int]]:
    digest = flow_digest(flow)
    counts: Counter[str] = Counter()
    for source in sources:
        if source.flow_sha256 != digest:
            counts.update(dict.fromkeys(_differences(store, source, flow), 1))
    return list(counts.items())


def echo_flow_changes(store: RunStore, sources: list[Run], flow: Flow) -> None:
    changes = flow_changes(store, sources, flow)
    if not changes:
        return
    many = len(sources) > 1
    used = "the source runs used" if many else f"run {sources[0].id} used"
    typer.echo(f"Flow {flow.name!r} differs from the flow {used}:", err=True)
    for change, count in changes:
        suffix = f" ({count} of {len(sources)} source runs)" if many else ""
        typer.echo(f"  {change}{suffix}", err=True)


def _differences(store: RunStore, source: Run, flow: Flow) -> list[str]:
    try:
        stored = Flow.model_validate_json(store.read_flow(source.id))
    except (OSError, ValidationError):
        return [NOT_COMPARABLE]
    return flow_differences(stored, flow)
