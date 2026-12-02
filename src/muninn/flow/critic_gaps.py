import json
import threading
from collections.abc import Mapping, Sequence
from typing import Any

from langchain_core.tools import BaseTool

from muninn.core.results import DeclinedGap
from muninn.flow.folders import reply_tool
from muninn.flow.ledger_tools import LedgerTools

GAP_WORDS = ("surface", "boundary", "subsystem", "attack_class")

type GapKey = tuple[str, str, str, str]


def gap_key(gap: Mapping[str, Any]) -> GapKey | None:
    """What names a missing unit of the critic: its surface, boundary, subsystem and attack class,
    the four words the skill derives a coverage ID from. None when one of them is not a string."""
    words = [gap.get(name) for name in GAP_WORDS]
    if not all(isinstance(word, str) for word in words):
        return None
    surface, boundary, subsystem, attack_class = (str(word) for word in words)
    return surface, boundary, subsystem, attack_class


class CriticGaps:
    """The missing units of the final coverage critic that muninn sent back last, and those the
    main agent declined as covered by units of the ledger, for the rest of the node.

    A decline names covering units that `ledger` holds as covered or candidate. A missing unit of
    a later critic with the same four words as a declined one counts as declined, for as long as
    the ledger still holds those units as covered or candidate. The main agent's tool calls of one
    reply run in threads, so one lock guards the state."""

    def __init__(self, ledger: LedgerTools) -> None:
        self._ledger = ledger
        self._lock = threading.Lock()
        self._sent: list[Mapping[str, Any]] = []
        self._declined: dict[GapKey, DeclinedGap] = {}

    def send(self, missing_units: Sequence[Mapping[str, Any]]) -> None:
        """Remember the missing units of the critic reply muninn sends back now, numbered from 1."""
        with self._lock:
            self._sent = list(missing_units)

    def declined_places(self, missing_units: Sequence[Mapping[str, Any]]) -> frozenset[int]:
        """The places, from 0, of the missing units that repeat a declined gap."""
        standing = {gap_key(gap.model_dump()) for gap in self.declined()}
        return frozenset(
            place for place, gap in enumerate(missing_units) if gap_key(gap) in standing
        )

    def declined(self) -> list[DeclinedGap]:
        """The declines whose covering units the ledger still holds as covered or candidate."""
        with self._lock:
            made = list(self._declined.values())
        return [gap for gap in made if self._covers(gap)]

    def _covers(self, gap: DeclinedGap) -> bool:
        try:
            self._ledger.covering(gap.covered_by)
        except ValueError:
            return False
        return True

    def decline_gap(self, gap: int, covered_by: list[str], reason: str) -> str:
        if not reason.strip():
            raise ValueError("give the reason why the units cover the gap")
        with self._lock:
            sent = list(self._sent)
        if not sent:
            raise ValueError(
                "muninn has sent back no missing unit of the final coverage critic, so there is "
                "no gap to decline"
            )
        if not 1 <= gap <= len(sent):
            raise ValueError(
                f"there is no gap {gap}: the critic's reply muninn sent back last names "
                f"{len(sent)} missing units, numbered from 1"
            )
        key = gap_key(sent[gap - 1])
        if key is None:
            raise ValueError(
                f"gap {gap} does not give surface, boundary, subsystem and attack_class as "
                "text, so muninn cannot tell it again; add it to the ledger instead"
            )
        covering = self._ledger.covering(covered_by)
        surface, boundary, subsystem, attack_class = key
        declined = DeclinedGap(
            surface=surface,
            boundary=boundary,
            subsystem=subsystem,
            attack_class=attack_class,
            covered_by=covering,
            reason=reason.strip(),
        )
        with self._lock:
            self._declined[key] = declined
        return (
            f"declined gap {gap} as covered by {', '.join(covering)}; muninn tells the next "
            "critic, and counts this gap as declined when a critic names it again"
        )

    def critic_note(self) -> str:
        """What the next critic is told about the declined gaps, or nothing when there are none."""
        declined = self.declined()
        if not declined:
            return ""
        listed = json.dumps([gap.model_dump() for gap in declined], indent=2, ensure_ascii=False)
        return (
            "The main agent declined these missing units of an earlier critic as covered by the "
            f"units of the ledger in covered_by:\n{listed}\nmuninn counts a missing unit with the "
            "same surface, boundary, subsystem and attack_class as one of them as declined and "
            "does not send it back. When the source shows that the covering units miss part of "
            "it, name that part as a missing unit of its own."
        )

    def tools(self) -> list[BaseTool]:
        return [
            reply_tool(
                self.decline_gap,
                "Decline a missing unit of the final coverage critic's reply that muninn sent "
                "you, because units of the ledger already cover it. gap is its number in "
                "missing_units, from 1. covered_by gives the handles (u1) or coverage_ids of the "
                "covering units, each covered or candidate. reason says how they cover it. A "
                "declined gap is not added to the ledger and gets no hunter. muninn tells the next "
                "critic, writes the decline in the result of the audit, and does not send the gap "
                "back again.",
            )
        ]
