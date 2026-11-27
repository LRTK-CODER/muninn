from dataclasses import dataclass

from muninn.core.errors import BudgetReachedError, SpendCapReachedError
from muninn.core.models import Billing
from muninn.core.ports import SpendBook
from muninn.core.spend import Payer, cap_reason, dollars, reached


@dataclass(slots=True)
class Allowance:
    """What one command may spend on model calls, shared by every node the command runs, and the
    spending book that holds the standing cap of each provider."""

    limit: float | None = None
    spent: float = 0.0
    cost_known: bool = True
    book: SpendBook | None = None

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
                f"budget of {dollars(self.limit)} is set but the cost of a model reply is "
                "unknown (no usage data), so muninn cannot keep to it"
            )
        if reached(self.limit, self.spent):
            raise BudgetReachedError(
                f"budget of {dollars(self.limit)} reached ({dollars(self.spent)} spent)"
            )

    def paid_by(self, payer: Payer) -> "PaidAllowance":
        return PaidAllowance(self, payer)


@dataclass(frozen=True, slots=True)
class PaidAllowance:
    """The command's allowance as one conversation sees it: its calls are charged to `payer`.

    `check` holds the command's budget and then, for a call billed to an API, the cap of the
    payer's provider against everything the book holds for it. `add` adds to the command's total
    and writes one line to the book for a reply billed to an API. A cost of None is written as a
    line with no amount, which the cap does not count."""

    command: Allowance
    payer: Payer

    def check(self) -> None:
        self.command.check()
        book = self._book()
        if book is None:
            return
        provider = self.payer.provider
        standing = book.provider_spend(provider)
        if standing.cap_usd is not None and reached(standing.cap_usd, standing.spent_usd):
            raise SpendCapReachedError(cap_reason(provider, standing.cap_usd, standing.spent_usd))

    def add(self, cost: float | None) -> None:
        self.command.add(cost)
        book = self._book()
        if book is not None:
            book.add(self.payer, cost)

    def paid_by(self, payer: Payer) -> "PaidAllowance":
        return self.command.paid_by(payer)

    def _book(self) -> SpendBook | None:
        return self.command.book if self.payer.billing is Billing.API else None
