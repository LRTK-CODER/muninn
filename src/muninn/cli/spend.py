import json
import math
from typing import Annotated

import typer

from muninn.adapters.api import API_KINDS
from muninn.adapters.paths import muninn_home
from muninn.adapters.spend_book import LocalSpendBook
from muninn.cli.common import fail
from muninn.core.flow import PROVIDERS
from muninn.core.spend import ProviderSpend, dollars

spend_app = typer.Typer(
    name="spend",
    help="See what model replies billed to an API cost, and set the cap of each provider.",
    no_args_is_help=True,
)

BILLED = ", ".join(sorted(API_KINDS))


def _above_zero(value: float) -> float:
    if not (math.isfinite(value) and value > 0):
        raise typer.BadParameter("must be a number greater than 0")
    return value


ProviderArgument = Annotated[str, typer.Argument(metavar="PROVIDER", help=f"One of {BILLED}.")]
DollarsArgument = Annotated[
    float, typer.Argument(metavar="DOLLARS", callback=_above_zero, help="An amount above 0.")
]


def _billed(provider: str) -> str:
    if provider not in API_KINDS:
        why = (
            f"{provider} is billed to a subscription, and muninn writes no spending for it"
            if provider in PROVIDERS
            else f"unknown provider {provider!r}"
        )
        fail(f"{why}. Give one of {BILLED}.")
    return provider


def _book() -> LocalSpendBook:
    return LocalSpendBook(muninn_home())


def _amount(value: float) -> float:
    return round(value, 6)


def _line(provider: str, spend: ProviderSpend) -> str:
    parts = [f"{provider}: "]
    if spend.cap_usd is None:
        parts.append(f"no cap, spent {dollars(spend.spent_usd)}")
    else:
        left = max(spend.cap_usd - spend.spent_usd, 0.0)
        parts.append(
            f"cap {dollars(spend.cap_usd)}, spent {dollars(spend.spent_usd)}, left {dollars(left)}"
        )
    if spend.unknown_replies:
        noun = "reply" if spend.unknown_replies == 1 else "replies"
        parts.append(f", {spend.unknown_replies} {noun} of unknown cost")
    return "".join(parts)


@spend_app.command("status")
def status(
    *,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
    runs: Annotated[
        list[str] | None,
        typer.Option("--run", metavar="ID", help="Also print what this run spent. Repeatable."),
    ] = None,
) -> None:
    """Print, for each provider with a cap or any spending, the cap, the amount spent and what is
    left."""
    book = _book()
    providers = book.providers()
    spent_by_run = {run_id: _amount(book.run_spent(run_id)) for run_id in runs or []}
    if as_json:
        typer.echo(
            json.dumps(
                {
                    "providers": {
                        name: {
                            "cap_usd": spend.cap_usd,
                            "spent_usd": _amount(spend.spent_usd),
                            "unknown_replies": spend.unknown_replies,
                        }
                        for name, spend in providers.items()
                    },
                    "runs": spent_by_run,
                }
            )
        )
        return
    if not providers:
        typer.echo("No spending recorded and no cap set.")
    for name, spend in providers.items():
        typer.echo(_line(name, spend))
    for run_id, spent in spent_by_run.items():
        typer.echo(f"Run {run_id}: {dollars(spent)}")


@spend_app.command("cap")
def cap(provider: ProviderArgument, usd: DollarsArgument) -> None:
    """Stop runs before a model call once what the provider's API replies cost reaches DOLLARS."""
    book = _book()
    book.set_cap(_billed(provider), usd)
    typer.echo(_line(provider, book.provider_spend(provider)))


@spend_app.command("uncap")
def uncap(provider: ProviderArgument) -> None:
    """Remove the cap of a provider."""
    _book().set_cap(_billed(provider), None)
    typer.echo(f"{provider}: no cap")


@spend_app.command("add")
def add(
    provider: ProviderArgument,
    usd: DollarsArgument,
    *,
    note: Annotated[str, typer.Option(help="What the money was spent on.")],
) -> None:
    """Write a line for money spent on a provider that muninn did not see."""
    if not note.strip():
        fail("--note must not be empty")
    book = _book()
    book.add_outside(_billed(provider), usd, note)
    typer.echo(_line(provider, book.provider_spend(provider)))
