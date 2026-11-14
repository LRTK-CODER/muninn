from collections.abc import Iterable
from datetime import datetime
from typing import NoReturn

import typer

from muninn.core.models import Billing

BILLING_TEXT = {Billing.SUBSCRIPTION: "subscription, API list price", Billing.API: "api"}


def fail(message: str) -> NoReturn:
    typer.echo(f"error: {message}", err=True)
    raise typer.Exit(1)


def local_time(value: datetime) -> str:
    return value.astimezone().strftime("%Y-%m-%d %H:%M %Z")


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
