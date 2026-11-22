import math
from dataclasses import dataclass

from muninn.core.errors import BudgetReachedError


def _amount(dollars: float) -> str:
    whole, _, fraction = f"{dollars:.6f}".rstrip("0").partition(".")
    return f"${whole}.{fraction.ljust(2, '0')}"


@dataclass(slots=True)
class Allowance:
    """What one command may spend on model calls, shared by every node the command runs."""

    limit: float | None = None
    spent: float = 0.0
    cost_known: bool = True

    def add(self, cost: float | None) -> None:
        if cost is None:
            self.cost_known = False
        else:
            self.spent += cost

    def check(self) -> None:
        if self.limit is None:
            return
        if not self.cost_known:
            raise BudgetReachedError(
                f"budget of {_amount(self.limit)} is set but the cost of a model reply is "
                "unknown (no usage data), so muninn cannot keep to it"
            )
        if self.spent > self.limit or math.isclose(self.spent, self.limit, rel_tol=1e-9):
            raise BudgetReachedError(
                f"budget of {_amount(self.limit)} reached ({_amount(self.spent)} spent)"
            )
