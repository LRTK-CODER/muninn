import json
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from muninn.core.ledger import EVIDENCE_FIELDS, Unit
from muninn.core.results import plural
from muninn.flow.folders import Attached, Attachment, reply_tool
from muninn.flow.hunting import HuntingTime
from muninn.flow.ledger_tools import MAX_REPORTED_CHARACTERS, LedgerTools, PlannedUnit
from muninn.flow.together import Together
from muninn.flow.verifiers import Started

HUNTER = "hunter"
HUNT_TOOL = "hunt_units"
NO_UNIT = "no unit of the coverage ledger is planned, so no hunter started"
NOT_STARTED = (
    "error: no sub-agent started: the hunting time ended before it started, and muninn deferred "
    "its unit"
)
RETRY_NOTE = (
    "A unit whose hunter failed is planned again with no owner. Call hunt_units again to start a "
    "fresh hunter for each unit that is planned."
)
_UNIT_FIELDS_LEFT_OUT = ("status", "agent_id", *EVIDENCE_FIELDS)


class Hunted(Started, Protocol):
    """What a hunter that muninn started returned: the text for the main agent, whether it reports
    a hunter that did not start or did not finish, and whether the hunting time was the reason."""

    @property
    def refused(self) -> bool: ...


class Subagents(Protocol):
    def agent_ids(self) -> frozenset[str]: ...

    def attach(self, attachments: Sequence[Attachment]) -> Attached:
        """The text of the attachments. Raises ValueError for one muninn cannot attach."""
        ...

    def reply_path(self, agent_id: str) -> str | None:
        """The path the main agent reads the kept reply of the sub-agent at, or None."""
        ...

    def refused_for_time(self) -> Hunted | None:
        """The refusal of a hunter once the hunting time is over, which also defers the planned
        units, or None while the time is open."""
        ...

    def start_hunter(self, message: str, agent_id: str, coverage_id: str) -> Hunted:
        """Run a general sub-agent with this ID as the hunter of one planned unit, as
        spawn_subagent does with `units`. The text holds no line about the hunting time."""
        ...


class HuntArguments(BaseModel):
    prompt: str = Field(
        description="The task every hunter gets, as the skill's hunter prompt says. muninn adds "
        "the agent_id and the unit of each hunter after it."
    )
    attachments: list[Attachment] = Field(
        default_factory=list,
        description="Files, or line ranges of files, whose text muninn appends once to the "
        "prompt of every hunter, as spawn_subagent does.",
    )


@dataclass(frozen=True, slots=True)
class _Ran:
    unit: PlannedUnit
    agent_id: str
    hunted: Hunted


@dataclass(frozen=True, slots=True)
class _Part:
    """The part of one hunter in the reply: its unit and agent, the first line of its text, which
    says what was applied or why it failed, and the rest of the text."""

    header: str
    first: str
    rest: str
    where: str | None
    cut_last: bool

    def text(self, cap: int) -> str:
        """The part with at most `cap` characters of the rest. A cut says how many characters it
        left out and where the whole reply is, and is made only when it makes the part shorter."""
        whole = f"{self.header}\n{self.first}" + (f"\n{self.rest}" if self.rest else "")
        if len(self.rest) <= cap:
            return whole
        where = f"; the whole reply is {self.where}" if self.where else ""
        marker = f"[{len(self.rest) - cap} more characters left out{where}]"
        kept = f"{self.rest[:cap]}\n" if cap else ""
        cut = f"{self.header}\n{self.first}\n{kept}{marker}"
        return cut if len(cut) < len(whole) else whole


def assignment(unit: Unit) -> dict[str, Any]:
    """The unit as the ledger holds it, without the state and the evidence of its owner. Of each
    archived attempt only the reason it was planned again stays."""
    kept = {name: value for name, value in unit.items() if name not in _UNIT_FIELDS_LEFT_OUT}
    if "attempts" in kept:
        kept["attempts"] = [
            {"reassignment_reason": attempt.get("reassignment_reason")}
            if isinstance(attempt, dict)
            else attempt
            for attempt in kept["attempts"] or []
        ]
    return kept


def hunter_message(shared: str, unit: PlannedUnit, agent_id: str) -> str:
    """What one hunter is sent: the prompt and the attachments that all hunters share, then the
    agent ID, the assignment of its unit and what its reply must be."""
    unit_text = json.dumps(assignment(unit.unit), indent=2, ensure_ascii=False)
    return (
        f"{shared}\n\n"
        f"muninn adds your agent_id: {agent_id}. Give it as the agent_id of each check you "
        "report.\n\n"
        f"muninn adds your unit {unit.handle} of the coverage ledger:\n{unit_text}\n\n"
        "Your reply is the skill's structured hunter result: exactly one JSON object and nothing "
        f"else. Its units holds the coverage_id {unit.coverage_id} once and no other unit."
    )


class Hunters:
    """The tool that starts the hunters of an audit whose ledger muninn keeps, all with one call:
    one `general` hunter for each planned unit, in the order of the handles, run together and no
    more than `limit` at once, the limit of the sub-agents of the node.

    Each hunter goes down the path of spawn_subagent with `units`, so its unit is claimed, its
    reply is checked against the unit and applied, and its conversation, its cost and its kept
    reply are as for any other sub-agent. Two calls do not overlap, so no unit gets two hunters.
    """

    def __init__(
        self,
        ledger: LedgerTools,
        subagents: Subagents,
        limit: int,
        hunting: HuntingTime | None = None,
    ) -> None:
        self._ledger = ledger
        self._subagents = subagents
        self._hunting = hunting
        self._together = Together(self._used_ids, limit)
        self._call = threading.Lock()

    def _used_ids(self) -> frozenset[str]:
        return self._subagents.agent_ids()

    def hunt_units(self, prompt: str, attachments: list[Attachment] | None = None) -> str:
        with self._call:
            late = self._subagents.refused_for_time()
            if late is not None:
                return late.text
            planned = self._ledger.planned_units()
            if not planned:
                return NO_UNIT
            attached = self._subagents.attach(attachments or [])
            ids = self._together.ids(HUNTER, len(planned))
            ran = self._together.run(
                list(zip(planned, ids, strict=True)),
                lambda job: self._hunt(prompt + attached.text, *job),
            )
            return self._summary(ran, attached.notes)

    def tools(self) -> list[BaseTool]:
        return [
            reply_tool(
                self.hunt_units,
                "Start one general hunter for each planned unit of the coverage ledger, in the "
                "order of their handles, run them together, and return one summary with a part "
                "for each hunter: its unit's handle, its agent_id, and what spawn_subagent "
                "returns for a hunter that was given units. Takes one prompt and attachments, "
                "which every hunter gets. muninn adds each hunter's agent_id, its unit from the "
                "ledger and the shape of its reply, so the prompt need not state them. There is "
                "no argument that picks units: defer a unit with update_unit before the call "
                "when no hunter should start for it, and plan a unit again with reassign_unit to "
                "have it hunted by the next call. A hunter's reply is checked against its unit "
                "and applied like the reply of a spawn_subagent hunter. After the hunting time "
                "no hunter starts.",
                HuntArguments,
            )
        ]

    def _hunt(self, shared: str, unit: PlannedUnit, agent_id: str) -> _Ran:
        message = hunter_message(shared, unit, agent_id)
        return _Ran(
            unit, agent_id, self._subagents.start_hunter(message, agent_id, unit.coverage_id)
        )

    def _summary(self, ran: Sequence[_Ran], notes: Sequence[str]) -> str:
        started = sum(not item.hunted.refused for item in ran)
        head = f"{HUNT_TOOL}: {plural(len(ran), 'unit')} planned, {plural(started, 'hunter')} ran"
        if started < len(ran):
            head += f", {len(ran) - started} not started"
        parts = [self._part(item) for item in ran]
        over = self._hunting is not None and self._hunting.over()
        refused = [item.hunted for item in ran if item.hunted.refused]
        tail: list[str] = []
        if refused:
            tail.append(refused[-1].text)
        elif not over and any(item.hunted.failed for item in ran):
            tail.append(RETRY_NOTE)
        tail += [f"muninn: {note}" for note in notes]
        if self._hunting is not None and not refused:
            tail.append(self._hunting.line())
        return _fit(head, parts, tail)

    def _part(self, item: _Ran) -> _Part:
        header = f"{item.unit.handle} | {item.agent_id}"
        if item.hunted.refused:
            return _Part(header, NOT_STARTED, "", None, cut_last=True)
        first, _, rest = item.hunted.text.partition("\n")
        where = self._subagents.reply_path(item.agent_id)
        return _Part(header, first, rest, where, cut_last=item.hunted.failed)


def _fit(head: str, parts: Sequence[_Part], tail: Sequence[str]) -> str:
    """The reply with all parts whole when it is no longer than MAX_REPORTED_CHARACTERS. When it
    is, the rest of each part is cut to one length, as long as the reply still fits with it, and
    the parts of hunters that failed or did not start stay whole. They are cut only when the
    first lines and the tail do not fit with every other part cut to its first line."""

    def render(cap: int, last_cap: int) -> str:
        texts = [part.text(last_cap if part.cut_last else cap) for part in parts]
        return "\n\n".join([head, *texts, *tail])

    top = max((len(part.rest) for part in parts), default=0)
    whole = render(top, top)
    if len(whole) <= MAX_REPORTED_CHARACTERS:
        return whole
    cap = _longest(lambda cap: len(render(cap, top)), top)
    if cap is not None:
        return render(cap, top)
    return render(0, _longest(lambda cap: len(render(0, cap)), top) or 0)


def _longest(size: Callable[[int], int], top: int) -> int | None:
    """The largest cap from 0 to `top` whose reply fits, or None when even 0 does not. The size
    never falls as the cap grows."""
    if size(0) > MAX_REPORTED_CHARACTERS:
        return None
    low, high = 0, top
    while low < high:
        middle = (low + high + 1) // 2
        if size(middle) <= MAX_REPORTED_CHARACTERS:
            low = middle
        else:
            high = middle - 1
    return low
