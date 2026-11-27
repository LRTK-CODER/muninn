import math
import re
from dataclasses import dataclass

from muninn.core.models import Billing

BILLED_PROVIDERS = ("anthropic", "openai")

_CAP_REASON = re.compile(r"spending cap of \$[\d.]+ for [a-z]+ reached \(\$[\d.]+ spent\)")


@dataclass(frozen=True, slots=True)
class Payer:
    """Who is charged for a model call: the provider, how it bills, and the run and node."""

    provider: str
    billing: Billing
    run_id: str
    node_id: str


@dataclass(frozen=True, slots=True)
class ProviderSpend:
    """What the spending book holds for one provider. `spent_usd` adds the known amounts only,
    and `unknown_replies` counts the lines whose amount is not known."""

    cap_usd: float | None
    spent_usd: float
    unknown_replies: int


def dollars(amount: float) -> str:
    whole, _, fraction = f"{amount:.6f}".rstrip("0").partition(".")
    return f"${whole}.{fraction.ljust(2, '0')}"


def reached(limit: float, spent: float) -> bool:
    return spent > limit or math.isclose(spent, limit, rel_tol=1e-9)


def cap_reason(provider: str, cap: float, spent: float) -> str:
    return f"spending cap of {dollars(cap)} for {provider} reached ({dollars(spent)} spent)"


def is_cap_reason(reason: str | None) -> bool:
    return reason is not None and _CAP_REASON.fullmatch(reason) is not None
