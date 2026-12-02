import json
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field, ValidationError, model_validator
from pydantic_core import InitErrorDetails, PydanticCustomError

from muninn.core.ledger import EVIDENCE_FIELDS, Unit
from muninn.core.results import plural
from muninn.flow.folders import Attached, Attachment, reply_tool
from muninn.flow.hunting import HuntingTime
from muninn.flow.ledger_tools import LEDGER_PATH, MAX_REPORTED_CHARACTERS, GivenUnit, PlannedUnit
from muninn.flow.verifiers import Started

HUNTER = "hunter"
HUNT_TOOL = "hunt_units"
NO_UNIT = "no unit of the coverage ledger is planned, so no hunter started"
NOT_STARTED = (
    "error: no sub-agent started: the hunting time ended before it started, and muninn deferred "
    "its unit"
)
DECLINED_NOTE = (
    "A unit whose hunter the API declined is deferred with the decline as its reason. muninn does "
    "not start a hunter for it again; plan it again with update_unit only when the task for it "
    "changes."
)
RETRY_NOTE = (
    "A unit whose hunter failed is planned again with no owner. Call hunt_units again to start a "
    "fresh hunter for each unit that is planned."
)
NO_UNITS_FOR_HUNT = (
    "hunt_units takes no units: it starts a hunter for every planned unit. To give a unit no "
    "hunter, defer it with update_unit in an earlier reply."
)
NO_UNITS_FOR_SPAWN = (
    "spawn_subagent takes no units here, because muninn starts the hunters. The tool that does "
    f"it is {HUNT_TOOL}."
)
LEDGER_LEFT_OUT = (
    f"{LEDGER_PATH} was left out of the attachments: muninn adds the units a hunter is given to "
    "its message, so the hunter need not read the whole ledger."
)
_LEFT_OUT = "{count} left out to keep this reply within the limit: ledger_overview shows the units"
_UNIT_FIELDS_LEFT_OUT = ("status", "agent_id", *EVIDENCE_FIELDS)


class Hunted(Started, Protocol):
    """What a hunter that muninn started returned: the text for the main agent, whether it reports
    a hunter that did not start or did not finish, and whether the hunter did not start because
    the hunting time was over."""

    @property
    def refused(self) -> bool: ...


class Subagents(Protocol):
    def attach(self, attachments: Sequence[Attachment], *, for_units: bool = False) -> Attached:
        """The text of the attachments. With `for_units`, the coverage ledger is left out and a
        note says so. Raises ValueError for one muninn cannot attach."""
        ...

    def reply_path(self, agent_id: str) -> str | None:
        """The path the main agent reads the kept reply of the sub-agent at, or None."""
        ...

    def refused_for_time(self) -> Hunted | None:
        """The refusal of a hunter once the hunting time is over, which also defers the planned
        units, or None while the time is open."""
        ...

    def give_units(self) -> list[GivenUnit]:
        """Give every planned unit to a new hunter with one change of the ledger, in the order of
        the handles. Empty when no unit is planned."""
        ...

    def run_hunters(
        self, given: Sequence[GivenUnit], message: Callable[[GivenUnit], str]
    ) -> Sequence[Hunted]:
        """Start the hunters of the units that `give_units` gave, in the order of the units, and
        return what each returned, in that order. The message of a hunter is `message` of its
        unit, made when the hunter is taken to start. A hunter that is not started because the
        hunting time ended gets no message, is refused, and its unit is deferred."""
        ...


def refuse_units(data: Any, message: str) -> Any:
    """Refuse a call that gives `units` with `message`: the schema shown to the model has no such
    argument, and validation would otherwise drop it and start work the call did not ask for. The
    refusal is an error located at `units`, since the tool node leaves out an error with no
    location when it tells the model what to fix."""
    if isinstance(data, dict) and data.get("units") is not None:
        refusal = InitErrorDetails(
            type=PydanticCustomError("units_refused", message), loc=("units",), input=data["units"]
        )
        raise ValidationError.from_exception_data("arguments", [refusal])
    return data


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

    @model_validator(mode="before")
    @classmethod
    def _no_units(cls, data: Any) -> Any:
        return refuse_units(data, NO_UNITS_FOR_HUNT)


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
    ran_and_failed: bool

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


def unit_block(unit: PlannedUnit) -> str:
    """The assignment of a unit as a hunter reads it, with its handle."""
    unit_text = json.dumps(assignment(unit.unit), indent=2, ensure_ascii=False)
    return f"muninn adds your unit {unit.handle} of the coverage ledger:\n{unit_text}"


def hunter_message(shared: str, unit: PlannedUnit, agent_id: str) -> str:
    """What one hunter is sent: the prompt and the attachments that all hunters share, then the
    agent ID, the assignment of its unit and what its reply must be."""
    return (
        f"{shared}\n\n"
        f"muninn adds your agent_id: {agent_id}. Give it as the agent_id of each check you "
        "report.\n\n"
        f"{unit_block(unit)}\n\n"
        "Your reply is the skill's structured hunter result: exactly one JSON object and nothing "
        f"else. Its units holds the coverage_id {unit.coverage_id} once and no other unit."
    )


class Hunters:
    """The tool that starts the hunters of an audit whose ledger muninn keeps, all with one call:
    one `general` hunter for each planned unit, in the order of the handles, run together and no
    more than the limit of the sub-agents of the node at once.

    A call works in two steps. First every planned unit is given to a hunter with one change of
    the ledger, and each hunter is sent its unit as that change left it. Then the hunters start
    in the order of the units. Each goes down the path of spawn_subagent with `units`, so its reply
    is checked against its unit and applied, and its conversation, its cost and its kept reply are
    as for any other sub-agent. Two calls do not overlap, so no unit gets two hunters.
    """

    def __init__(self, subagents: Subagents, hunting: HuntingTime | None = None) -> None:
        self._subagents = subagents
        self._hunting = hunting
        self._call = threading.Lock()

    def hunt_units(self, prompt: str, attachments: list[Attachment] | None = None) -> str:
        with self._call:
            late = self._subagents.refused_for_time()
            if late is not None:
                return late.text
            attached = self._subagents.attach(attachments or [], for_units=True)
            given = self._subagents.give_units()
            if not given:
                return NO_UNIT
            shared = prompt + attached.text

            def message(item: GivenUnit) -> str:
                return hunter_message(shared, item.unit, item.agent_id)

            ran = [
                _Ran(item.unit, item.agent_id, hunted)
                for item, hunted in zip(
                    given, self._subagents.run_hunters(given, message), strict=True
                )
            ]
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
                "no argument that picks units: defer a unit with update_unit in an earlier reply "
                "when no hunter should start for it, and plan a unit again with reassign_unit to "
                "have it hunted by the next call. A hunter's reply is checked against its unit "
                "and applied like the reply of a spawn_subagent hunter. After the hunting time "
                "no hunter starts.",
                HuntArguments,
            )
        ]

    def _summary(self, ran: Sequence[_Ran], notes: Sequence[str]) -> str:
        started = sum(not item.hunted.refused for item in ran)
        head = f"{HUNT_TOOL}: {plural(len(ran), 'unit')} planned, {plural(started, 'hunter')} ran"
        if started < len(ran):
            head += f", {len(ran) - started} not started"
        parts = [self._part(item) for item in ran]
        hunting = self._hunting
        over = hunting is not None and hunting.over()
        refused = any(item.hunted.refused for item in ran)
        tail: list[str] = []
        if refused and hunting is not None:
            tail.append(hunting.refusal())
        elif not over and any(item.hunted.failed and not item.hunted.was_declined for item in ran):
            tail.append(RETRY_NOTE)
        if any(item.hunted.was_declined for item in ran):
            tail.append(DECLINED_NOTE)
        tail += [f"muninn: {note}" for note in notes]
        if hunting is not None and not refused:
            tail.append(hunting.line())
        return _fit(head, parts, tail)

    def _part(self, item: _Ran) -> _Part:
        header = f"{item.unit.handle} | {item.agent_id}"
        if item.hunted.refused:
            return _Part(header, NOT_STARTED, "", None, cut_last=True, ran_and_failed=False)
        first, _, rest = item.hunted.text.partition("\n")
        where = self._subagents.reply_path(item.agent_id)
        failed = item.hunted.failed
        return _Part(
            header,
            first,
            rest,
            where,
            cut_last=failed,
            ran_and_failed=failed,
        )


def _fit(head: str, parts: Sequence[_Part], tail: Sequence[str]) -> str:
    """The reply with all parts whole when it is no longer than MAX_REPORTED_CHARACTERS. When it
    is, the rest of each part is cut to one length, as long as the reply still fits with it, and
    the parts of hunters that failed or did not start stay whole. They are cut only when the
    first lines and the tail do not fit with every other part cut to its first line. When even
    the first lines do not fit, the head and the tail stay whole and parts are left out."""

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
    last_cap = _longest(lambda cap: len(render(0, cap)), top)
    if last_cap is not None:
        return render(0, last_cap)
    return _with_parts_left_out(head, parts, tail)


def _with_parts_left_out(head: str, parts: Sequence[_Part], tail: Sequence[str]) -> str:
    """The head, as many parts cut to their first line as fit, a line that says how many were
    left out, and the tail. The parts of hunters that ran and failed come first, then the others
    in the order of the units, until one does not fit. The parts kept stay in the order of the
    units."""
    texts = [part.text(0) for part in parts]
    order = [i for i, part in enumerate(parts) if part.ran_and_failed]
    order += [i for i, part in enumerate(parts) if not part.ran_and_failed]

    def render(kept: set[int]) -> str:
        shown = [texts[i] for i in range(len(parts)) if i in kept]
        left = len(parts) - len(kept)
        note = [_LEFT_OUT.format(count=plural(left, "part"))] if left else []
        return "\n\n".join([head, *shown, *note, *tail])

    kept: set[int] = set()
    for i in order:
        if len(render(kept | {i})) > MAX_REPORTED_CHARACTERS:
            break
        kept.add(i)
    return render(kept)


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
