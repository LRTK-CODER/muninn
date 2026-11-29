import math
import unicodedata
from collections.abc import Iterable
from datetime import UTC, date, datetime
from typing import Annotated, NoReturn

import typer

from muninn.adapters.paths import muninn_home
from muninn.adapters.providers import default_providers
from muninn.adapters.run_store import LocalRunStore
from muninn.core.models import Billing, Run, RunStatus, note_is_chat_mark
from muninn.core.usage import Usage, UsageWindow
from muninn.flow.ports import ModelProvider

RepeatOption = Annotated[
    int | None,
    typer.Option(
        "--repeat",
        metavar="N",
        help="Passes (1 to 5) of every node whose results can be merged. "
        "Default: the flow file's value.",
    ),
]


HuntingMinutesOption = Annotated[
    float | None,
    typer.Option(
        "--hunting-minutes",
        metavar="MINUTES",
        help="Minutes from the start of an audit node after which no new analysis starts. "
        "Coverage units that are not analysed by then are deferred, and the result says so. "
        "0 turns the limit off. Default: the flow file's value.",
    ),
]


def _positive_budget(value: float | None) -> float | None:
    if value is not None and not (math.isfinite(value) and value > 0):
        raise typer.BadParameter("must be a number greater than 0")
    return value


BudgetOption = Annotated[
    float | None,
    typer.Option(
        "--budget",
        metavar="DOLLARS",
        callback=_positive_budget,
        help="Stop before the next model call once this command's model calls have cost "
        "this much, at list price. Resume with `run resume`. Default: no limit.",
    ),
]

BILLING_TEXT = {Billing.SUBSCRIPTION: "subscription, API list price", Billing.API: "api"}


def fail(message: str) -> NoReturn:
    typer.echo(f"error: {visible(message)}", err=True)
    raise typer.Exit(1)


def refuse_chat_note(option: str, value: str | None) -> None:
    if value is not None and note_is_chat_mark(value):
        fail(
            f"{option} {value!r} is the note that `node chat` gives the run it makes "
            "('chat with <node> of <run>' or 'update by chat with <node> of <run>'). "
            "Use another text."
        )


def model_provider(ctx: typer.Context) -> ModelProvider:
    provider: ModelProvider | None = (ctx.obj or {}).get("model_provider")
    return provider or default_providers(muninn_home())


def local_time(value: datetime) -> str:
    return value.astimezone().strftime("%Y-%m-%d %H:%M %Z")


def format_usage(usage: Usage | None, now: datetime | None = None) -> str:
    """Show each usage window as `5h 63% (resets 12:44)`; nothing when none was measured."""
    today = (now or datetime.now(UTC)).astimezone().date()
    return " · ".join(_window_text(window, today) for window in usage or ())


def _window_text(window: UsageWindow, today: date) -> str:
    reset = window.resets_at.astimezone()
    layout = "%H:%M" if reset.date() == today else "%m-%d %H:%M"
    return (
        f"{_window_label(window.minutes)} {window.used_ratio * 100:.0f}% "
        f"(resets {reset.strftime(layout)})"
    )


def _window_label(minutes: int) -> str:
    if minutes % (24 * 60) == 0:
        return f"{minutes // (24 * 60)}d"
    if minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"


def format_seconds(value: float) -> str:
    minutes, seconds = divmod(round(value), 60)
    return f"{minutes}m{seconds:02d}s" if minutes else f"{seconds}s"


def cost_text(cost: float | None, billings: Iterable[Billing | None]) -> str:
    if cost is None:
        return "unknown"
    kinds = sorted({BILLING_TEXT[billing] for billing in billings if billing})
    amount = f"${cost:.4f}" if 0 < cost < 0.01 else f"${cost:.2f}"
    return f"{amount} ({'; '.join(kinds)})" if kinds else amount


def total_cost(costs: Iterable[float | None]) -> float | None:
    values = list(costs)
    return None if any(value is None for value in values) else sum(v for v in values if v)


def run_status_text(store: LocalRunStore, run: Run) -> str:
    stale = run.status is RunStatus.RUNNING and not store.is_run_held(run)
    return f"{run.status} (stale)" if stale else str(run.status)


def run_cost_text(store: LocalRunStore, run_id: str) -> str:
    """The run's cost, labeled with the billing of every model that ran in it: the nodes' and the
    sub-agents' of its audit nodes."""
    nodes = store.list_node_runs(run_id)
    billings = [node.billing for node in nodes]
    for node in nodes:
        if node.kind == "audit":
            billings.extend(record.billing for record in store.list_subagents(run_id, node.node_id))
    return cost_text(total_cost(n.cost_usd for n in nodes), billings)


BIDI_CONTROLS = frozenset(
    "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)


def visible(text: str) -> str:
    """The text with its control characters written out, so they do not act on the terminal.

    The bidirectional controls are written out too: they change the order a line appears to read.
    """
    return "".join(
        repr(char)[1:-1]
        if char not in "\n\t" and (unicodedata.category(char) == "Cc" or char in BIDI_CONTROLS)
        else char
        for char in text
    )
