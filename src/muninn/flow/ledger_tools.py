import contextlib
import functools
import json
import re
import tempfile
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from uuid import uuid4

from langchain_core.tools import BaseTool

from muninn.core.audit import ScriptRun, fingerprint_problems, is_agent_id
from muninn.core.errors import ToolUnavailableError
from muninn.core.ledger import (
    SHOWN_ID_CHARACTERS,
    Candidate,
    HandleTable,
    NewUnit,
    Record,
    Unit,
    largest_wave,
    new_unit,
    overview,
    reassigned,
    record_problems,
    shown,
    with_fields,
    with_record,
    with_units,
    without_record,
)
from muninn.core.replies import (
    HunterReply,
    ReplyKind,
    Verdict,
    assignment_problems,
    hunter_refusal,
    planned_again,
    read_hunter,
    read_verdict,
    remembered,
    reply_kind,
    verdict_record,
    with_result,
    with_source_check,
)
from muninn.core.results import plural
from muninn.flow.audit_check import FINDINGS_FILE, LEDGER_FILE
from muninn.flow.audit_tools import OUTPUT
from muninn.flow.folders import Folders, reply_tool
from muninn.flow.hunting import (
    HUNTING_TIME_OVER,
    HuntingTime,
    deferred_by_the_limit,
    deferred_for,
    is_deferred_for_the_limit,
)
from muninn.flow.ports import SkillScripts
from muninn.flow.replies import Replies

LEDGER_PATH = f"{OUTPUT}/{LEDGER_FILE}"
FINDINGS_PATH = f"{OUTPUT}/{FINDINGS_FILE}"
MAX_VALIDATOR_CHARACTERS = 6000
MAX_ADDED_LINES = 40
ADDED_LABEL_CHARACTERS = 60
MAX_REASON_CHARACTERS = 300
MAX_REPORTED_CHARACTERS = 20_000
MAX_SHOWN_FINGERPRINTS = 5
COVERING = ("covered", "candidate")
_VALIDATOR_ERROR = re.compile(r"^ERROR: (?:\$\[\d+\]\.)?(.*)$", re.MULTILINE)

_KEPT = (
    f"muninn keeps {LEDGER_FILE} and {FINDINGS_FILE} in this audit, so write_file and edit_file "
    "do not change them. Read them with read_file or ledger_overview. Change the ledger with "
    "add_units, apply_reply, update_unit and reassign_unit, and the records with apply_reply, "
    "put_record and remove_record. Each of them saves only what the skill's validator accepts."
)
KEPT_FILES = {LEDGER_PATH: _KEPT, FINDINGS_PATH: _KEPT}


@dataclass(frozen=True, slots=True)
class _Change:
    units: list[Unit]
    table: HandleTable
    reply: str
    record: Record | None = None


@dataclass(frozen=True, slots=True)
class _Settled:
    """The ledger after a hunter's reply: the units that took their result, and the units that
    went back to planned, each with the reason."""

    units: list[Unit]
    kept: dict[str, Unit]
    back: dict[str, str]


@dataclass(frozen=True, slots=True)
class _Applied:
    """What a hunter's reply did, for the summary: the ledger after it, the reply when it could be
    read, the candidates that were remembered, how many entries named units that were not given,
    and why the reply could not be read when it could not."""

    settled: _Settled
    reading: HunterReply | None
    found: Mapping[str, Candidate]
    ignored: int = 0
    skipped: Mapping[str, str] = field(default_factory=dict)
    unreadable: str | None = None


@dataclass(frozen=True, slots=True)
class PlannedUnit:
    """A unit that is planned: its coverage ID, its handle and the unit as the ledger holds it."""

    coverage_id: str
    handle: str
    unit: Unit


@dataclass(frozen=True, slots=True)
class GivenUnit:
    """A unit that `give_planned` gave to a hunter: the unit as the change left it, and who."""

    unit: PlannedUnit
    agent_id: str


class LedgerTools:
    """The tools that change coverage-ledger.json and findings.json for the main agent, in an
    audit whose files muninn keeps.

    Each change reads the file, changes it, sorts it and runs the skill's validator on the result
    before it saves anything, all under the lock of `folders`. A change that the validator
    refuses is refused with the validator's text, and the file is as it was. A validator that
    cannot run raises ToolUnavailableError, which ends the node. The handles of the units are
    kept in `handles`, a file outside the output folder.
    """

    def __init__(  # noqa: PLR0913
        self,
        folders: Folders,
        output: Path,
        scripts: SkillScripts,
        handles: Path,
        replies: Replies,
        hunting: HuntingTime | None = None,
        *,
        hunters_by_muninn: bool = False,
    ) -> None:
        self._folders = folders
        self._output = output
        self._scripts = scripts
        self._handles = handles
        self._replies = replies
        self._hunting = hunting
        self._hunters_by_muninn = hunters_by_muninn
        self._given: set[str] = set()
        self._holding: dict[str, str] = {}
        self._holding_lock = threading.Lock()
        self._declined: set[str] = set()
        self._declined_lock = threading.Lock()
        self._declined_verifiers: dict[str, set[str]] = {}

    def start(self) -> None:
        """Make findings.json hold no records when it is not there, so that an audit with no
        candidate has the file the output check needs, and the folder of the replies."""
        self._replies.start()
        if not (self._output / FINDINGS_FILE).exists():
            self._folders.rewrite_file(FINDINGS_PATH, lambda _: _dump([]), create=True)

    def ledger_overview(self) -> str:
        units = self._units(self._read(LEDGER_FILE))
        records = self._records(self._read(FINDINGS_FILE))
        text = overview(units, records, self._table().with_units(units), self._replies.candidates())
        return text if self._hunting is None else f"{text}\n{self._hunting.line()}"

    def defer_after_limit(self, *, running: bool = False) -> int:
        """After the hunting time, defer every planned unit with the reason hunting_time_over. With
        `running`, a unit that is in_progress is deferred too: use it when no hunter runs. Returns
        the number of units deferred, and changes nothing before the limit."""
        if self._hunting is None or not self._hunting.over():
            return 0
        wanted = {"planned", "in_progress"} if running else {"planned"}
        if not any(unit.get("status") in wanted for unit in self._units(self._read(LEDGER_FILE))):
            return 0
        count = 0

        def make(old: list[Unit], table: HandleTable) -> _Change:
            nonlocal count
            now = {
                unit["coverage_id"]: deferred_by_the_limit(unit)
                for unit in old
                if unit.get("status") in wanted
            }
            count = len(now)
            return _Change(_replaced(old, now), table, "")

        self._change_ledger(make)
        self._hunting.add_deferred(count)
        return count

    def deferred_for_the_limit(self) -> int:
        """How many units the ledger defers for the hunting limit now, whoever deferred them."""
        units = self._units(self._read(LEDGER_FILE))
        return sum(1 for unit in units if is_deferred_for_the_limit(unit))

    def deferred_for_a_decline(self) -> int:
        """How many units that muninn deferred for a declined hunter the ledger still holds as
        deferred. A unit the main agent planned again does not count until it is deferred again."""
        units = self._units(self._read(LEDGER_FILE))
        with self._declined_lock:
            declined = set(self._declined)
        return sum(
            1
            for unit in units
            if unit["coverage_id"] in declined and unit.get("status") == "deferred"
        )

    def remember_declined_verifiers(self, tool: str, fingerprints: Iterable[str]) -> None:
        """Remember, for the rest of the run, the fingerprints whose verifier a verifier tool
        started and the API declined."""
        with self._declined_lock:
            self._declined_verifiers.setdefault(tool, set()).update(fingerprints)

    def declined_verifiers(self, tool: str) -> frozenset[str]:
        """The fingerprints whose verifier this verifier tool started and the API declined."""
        with self._declined_lock:
            return frozenset(self._declined_verifiers.get(tool, ()))

    def covering(self, names: Sequence[str]) -> list[str]:
        """The coverage IDs of the units these handles or coverage IDs name, each covered or a
        candidate. Raises ValueError with a line for each name that is neither."""
        if not names:
            raise ValueError("name at least one unit that covers the gap")
        units = self._units(self._read(LEDGER_FILE))
        table = self._table().with_units(units)
        found: list[str] = []
        problems: list[str] = []
        for name in names:
            try:
                coverage_id, handle = self._named(name, units, table)
            except ValueError as error:
                problems.append(str(error))
                continue
            status = _one(units, coverage_id).get("status")
            if status in COVERING:
                found.append(coverage_id)
            else:
                problems.append(f"{handle} is {status}")
        if problems:
            raise ValueError(
                "; ".join(problems) + "; a gap is declined only with units that are covered or "
                "candidate"
            )
        return found

    def add_units(self, units: list[NewUnit]) -> str:
        if not units:
            raise ValueError("give at least one unit")
        over = self._hunting is not None and self._hunting.over()
        deferred = 0

        def make(old: list[Unit], table: HandleTable) -> _Change:
            nonlocal deferred
            wave = largest_wave(old)
            specs = [
                spec.model_copy(update={"status": "deferred", "unresolved": [HUNTING_TIME_OVER]})
                if over and spec.status == "planned"
                else spec
                for spec in units
            ]
            deferred = sum(1 for spec, kept in zip(specs, units, strict=True) if spec is not kept)
            made = [
                new_unit(
                    spec, self._coverage_id(number, spec), wave if spec.wave is None else spec.wave
                )
                for number, spec in enumerate(specs, 1)
            ]
            added = with_units(old, made)
            table = table.with_ids(unit["coverage_id"] for unit in made)
            lines = [
                f"{table.handle(unit['coverage_id'])} "
                f"{shown(unit['surface'], ADDED_LABEL_CHARACTERS)}"
                for unit in made[:MAX_ADDED_LINES]
            ]
            if len(made) > MAX_ADDED_LINES:
                lines.append(f"and {len(made) - MAX_ADDED_LINES} more")
            head = f"added {plural(len(made), 'unit')}; the ledger has {plural(len(added), 'unit')}"
            if deferred:
                head += (
                    f"\nthe hunting time is over, so muninn deferred {plural(deferred, 'unit')} "
                    f"of them with the reason {HUNTING_TIME_OVER}"
                )
            return _Change(added, table, "\n".join([head, *lines]))

        reply = self._change_ledger(make)
        if self._hunting is not None:
            self._hunting.add_deferred(deferred)
        return reply

    def update_unit(self, unit: str, fields: dict[str, Any]) -> str:
        renamed: list[tuple[str, str]] = []

        def make(old: list[Unit], table: HandleTable) -> _Change:
            coverage_id, handle = self._named(unit, old, table)
            hunter = self._holder(coverage_id)
            if hunter is not None:
                raise ValueError(
                    f"{handle} was not changed: it is with {hunter}, the hunter that hunt_units "
                    "started for it, and a unit stays as its hunter was sent it until the hunter "
                    "has returned. Change it after hunt_units has returned"
                )
            changed = with_fields(_one(old, coverage_id), fields, self._derived_coverage_id)
            known = {entry["coverage_id"] for entry in old if entry["coverage_id"] != coverage_id}
            if changed["coverage_id"] in known:
                taken = shown(changed["coverage_id"], SHOWN_ID_CHARACTERS)
                raise ValueError(
                    f"a unit with coverage_id {taken!r} is already in the ledger; those "
                    "canonical_refs belong to another unit"
                )
            now = [changed if entry["coverage_id"] == coverage_id else entry for entry in old]
            table = table.renamed(coverage_id, changed["coverage_id"])
            renamed[:] = [(coverage_id, changed["coverage_id"])]
            names = ", ".join(sorted(fields))
            reply = f"updated {handle} ({names}); it is now {changed.get('status')}"
            return _Change(now, table, reply)

        reply = self._change_ledger(make)
        with self._declined_lock:
            for old_id, new_id in renamed:
                if old_id in self._declined:
                    self._declined.discard(old_id)
                    self._declined.add(new_id)
        return reply

    def reassign_unit(self, unit: str, reason: str) -> str:
        if self._hunting is not None and self._hunting.over():
            raise ValueError(
                "the hunting time is over, so no hunter can take a unit again; muninn did not "
                "reassign it and its evidence stays in the unit"
            )

        def make(old: list[Unit], table: HandleTable) -> _Change:
            coverage_id, handle = self._named(unit, old, table)
            again = reassigned(_one(old, coverage_id), reason)
            now = [again if entry["coverage_id"] == coverage_id else entry for entry in old]
            reply = (
                f"reassigned {handle}: its evidence is archived in attempts, and it is planned "
                f"again in wave {again['wave']} with no owner"
            )
            return _Change(now, table, reply)

        return self._change_ledger(make)

    def put_record(self, record: dict[str, Any]) -> str:
        def make(old: list[Record]) -> tuple[list[Record], str]:
            problems = record_problems(record, self._units(self._read(LEDGER_FILE)))
            if problems:
                raise ValueError("\n".join(problems))
            now = with_record(old, record)
            return now, _saved(record, len(now))

        return self._change_records(make)

    def remove_record(self, fingerprint: str) -> str:
        def make(old: list[Record]) -> tuple[list[Record], str]:
            now = without_record(old, fingerprint)
            left = plural(len(now), "record")
            return now, f"removed the record {fingerprint}; {FINDINGS_FILE} has {left}"

        return self._change_records(make)

    def apply_reply(self, agent_id: str) -> str:
        if not is_agent_id(agent_id):
            raise ValueError(
                f"{shown(str(agent_id), SHOWN_ID_CHARACTERS)!r} is not a canonical lowercase "
                "agent ID; give the agent_id the sub-agent was started with"
            )
        if agent_id in self._given:
            raise ValueError(
                f"{agent_id} was started with units, so muninn applied its reply to those units "
                "when it ended; a second application would not know which units it was given. "
                "Change a unit with update_unit"
            )
        text = self._replies.read(agent_id)
        if text is None:
            kept = ", ".join(self._replies.agents()) or "no sub-agent yet"
            raise ValueError(
                f"muninn keeps no reply of {shown(agent_id, SHOWN_ID_CHARACTERS)!r}; it keeps the "
                f"replies of: {kept}. Only a sub-agent started with an agent_id has one"
            )
        where = self._replies.path_of(agent_id)
        try:
            value = json.loads(text, parse_constant=_constant)
        except (ValueError, RecursionError):
            raise ValueError(
                f"the reply of {agent_id} is not one JSON value, so muninn cannot apply it; "
                f"it is in {where}"
            ) from None
        match reply_kind(value):
            case ReplyKind.HUNTER:
                if self._hunters_by_muninn:
                    raise ValueError(
                        f"the reply of {agent_id} is a hunter's reply, and in this audit muninn "
                        "applies a hunter's reply only for a hunter that hunt_units started. To "
                        "have a unit hunted, plan it and call hunt_units: reassign_unit plans a "
                        "unit again"
                    )
                return self._apply_hunter(read_hunter(value), agent_id)
            case ReplyKind.CANDIDATE_VERIFIER:
                return self._apply_candidate(read_verdict(value), agent_id, save=True)
            case ReplyKind.RECORD_VERIFIER:
                return self._apply_record(read_verdict(value), save=True)
            case _:
                raise ValueError(
                    f"the reply of {agent_id} is of no kind muninn applies: a hunter's reply has "
                    "units, a candidate verifier's has a decision and a record, and a record "
                    "verifier's has the decision verified or replace"
                )

    def reply_problem(self, text: str, agent_id: str) -> str | None:
        """Why `apply_reply` would refuse this reply of the verifier `agent_id`, or None when it
        would apply it. It takes the same path as `apply_reply`, up to the point where it would
        write, and saves nothing."""
        try:
            value = json.loads(text, parse_constant=_constant)
            match reply_kind(value):
                case ReplyKind.CANDIDATE_VERIFIER:
                    self._apply_candidate(read_verdict(value), agent_id, save=False)
                case ReplyKind.RECORD_VERIFIER:
                    self._apply_record(read_verdict(value), save=False)
                case _:
                    return "the reply is not a verifier's"
        except (ValueError, RecursionError) as error:
            return str(error)
        return None

    def claim(self, names: Sequence[str], agent_id: str) -> list[PlannedUnit]:
        """Give planned units to a hunter: they become in_progress, owned by `agent_id`. Returns
        each unit as the change left it, in the order given. Nothing changes unless every name is a
        different unit that is planned."""
        claimed: list[PlannedUnit] = []

        def make(old: list[Unit], table: HandleTable) -> _Change:
            ids = [self._named(name, old, table)[0] for name in names]
            seen: set[str] = set()
            for coverage_id in ids:
                handle = table.handle(coverage_id) or "?"
                if coverage_id in seen:
                    raise ValueError(f"unit {handle} is named twice in units")
                seen.add(coverage_id)
                status = _one(old, coverage_id).get("status")
                if status != "planned":
                    raise ValueError(
                        f"unit {handle} is {status}, not planned; only a planned unit can be "
                        "given to a sub-agent"
                    )
            given = {
                coverage_id: {
                    **_one(old, coverage_id),
                    "status": "in_progress",
                    "agent_id": agent_id,
                }
                for coverage_id in ids
            }
            claimed.extend(
                PlannedUnit(coverage_id, table.handle(coverage_id) or "?", given[coverage_id])
                for coverage_id in ids
            )
            return _Change(_replaced(old, given), table, "")

        self._change_ledger(make)
        self._given.add(agent_id)
        return claimed

    def give_planned(self, pick: Callable[[int], list[str]]) -> list[GivenUnit]:
        """Give every planned unit to a hunter with one change of the ledger: in the order of the
        handles, each becomes in_progress for the next agent ID of `pick(count)`. Returns each unit
        as the change left it, with its hunter. Nothing changes, and `pick` is not called, when no
        unit is planned. A change the validator refuses is a ValueError and gives nothing.

        Each hunter holds its unit, and `update_unit` refuses the unit, until `returned`."""
        if not any(
            unit.get("status") == "planned" for unit in self._units(self._read(LEDGER_FILE))
        ):
            return []
        given: list[GivenUnit] = []

        def make(old: list[Unit], table: HandleTable) -> _Change:
            planned = _planned(old, table)
            if not planned:
                return _Change(old, table, "")
            changes: dict[str, Unit] = {}
            for item, agent_id in zip(planned, pick(len(planned)), strict=True):
                unit = {**item.unit, "status": "in_progress", "agent_id": agent_id}
                changes[item.coverage_id] = unit
                given.append(GivenUnit(PlannedUnit(item.coverage_id, item.handle, unit), agent_id))
            with self._holding_lock:
                self._holding.update({item.unit.coverage_id: item.agent_id for item in given})
                self._given.update(item.agent_id for item in given)
            return _Change(_replaced(old, changes), table, "")

        try:
            self._change_ledger(make)
        except BaseException:
            with self._holding_lock:
                for item in given:
                    self._holding.pop(item.unit.coverage_id, None)
                    self._given.discard(item.agent_id)
            raise
        return given

    def returned(self, agent_ids: Iterable[str]) -> None:
        """Tell the ledger that these hunters have returned, or will never start: their units can
        be changed with update_unit again."""
        gone = set(agent_ids)
        with self._holding_lock:
            for coverage_id in [key for key, hunter in self._holding.items() if hunter in gone]:
                del self._holding[coverage_id]

    def release(self, coverage_ids: Sequence[str], agent_id: str) -> list[str]:
        """Plan units again that are still in_progress with `agent_id`, with no owner. Returns
        their handles."""
        return self.release_all(dict.fromkeys(coverage_ids, agent_id))

    def release_all(self, owners: Mapping[str, str]) -> list[str]:
        """Plan every unit of `owners` again that is still in_progress with the hunter that
        `owners` names for it, with no owner, in one change of the ledger. Returns their handles."""
        released: list[str] = []

        def make(old: list[Unit], table: HandleTable) -> _Change:
            back = {
                coverage_id: planned_again(unit)
                for unit in old
                if (coverage_id := unit["coverage_id"]) in owners
                and unit.get("status") == "in_progress"
                and unit.get("agent_id") == owners[coverage_id]
            }
            released.extend(table.handle(coverage_id) or "?" for coverage_id in back)
            return _Change(_replaced(old, back), table, "")

        self._change_ledger(make)
        self.defer_after_limit()
        return released

    def defer_declined(self, coverage_ids: Sequence[str], agent_id: str, reason: str) -> list[str]:
        """Defer the units that are still in_progress with `agent_id`, with no owner and `reason`
        as their only reason, in one change of the ledger. Returns their handles. Unlike a unit
        planned again, a deferred unit is not given to another hunter by muninn. muninn remembers
        the units it deferred here, so that the end of the audit does not read the reasons the main
        agent can edit."""
        deferred: list[str] = []
        ids: list[str] = []

        def make(old: list[Unit], table: HandleTable) -> _Change:
            now = {
                coverage_id: deferred_for(unit, reason)
                for unit in old
                if (coverage_id := unit["coverage_id"]) in coverage_ids
                and unit.get("status") == "in_progress"
                and unit.get("agent_id") == agent_id
            }
            deferred[:] = [table.handle(coverage_id) or "?" for coverage_id in now]
            ids[:] = list(now)
            return _Change(_replaced(old, now), table, "")

        self._change_ledger(make)
        with self._declined_lock:
            self._declined.update(ids)
        return deferred

    def defer_unstarted(self, owners: Mapping[str, str]) -> int:
        """After the hunting time, defer every unit of `owners` that is still in_progress with the
        hunter that `owners` names for it, with the reason hunting_time_over, in one change of the
        ledger, and count them for the hunting time. Returns the number of units deferred. Use it
        for hunters that never started: their units do not pass through planned."""
        hunting = self._hunting
        if hunting is None:
            return 0
        count = 0

        def make(old: list[Unit], table: HandleTable) -> _Change:
            nonlocal count
            now = {
                coverage_id: deferred_by_the_limit(unit)
                for unit in old
                if (coverage_id := unit["coverage_id"]) in owners
                and unit.get("status") == "in_progress"
                and unit.get("agent_id") == owners[coverage_id]
            }
            count = len(now)
            return _Change(_replaced(old, now), table, "")

        self._change_ledger(make)
        hunting.add_deferred(count)
        return count

    def hunter_problems(self, reply: str, agent_id: str, assigned: Sequence[str]) -> list[str]:
        """What stops the reply of a hunter that was given the `assigned` units from being applied:
        it does not read, it misses or adds a unit, or a unit breaks the validator. The ledger is
        not changed. The coverage IDs are written out in full."""
        reading, why = _read_units_reply(reply)
        if reading is None:
            return [why]
        reading = _by_coverage_id(reading, self._table(), assigned)
        problems = assignment_problems(reading, assigned)
        old = self._units(self._read(LEDGER_FILE))
        by_id = {unit["coverage_id"]: unit for unit in old}
        changes, wrong = _results(by_id, _single(reading, assigned), agent_id)
        problems += [f"unit {coverage_id}: {error}" for coverage_id, error in wrong.items()]
        try:
            failing = self._failing(old, changes)
        except ValueError as error:
            return [*problems, f"the units together: {error}"]
        return [
            *problems,
            *(f"unit {coverage_id}: {error}" for coverage_id, error in failing.items()),
        ]

    def settle(self, reply: str, agent_id: str, assigned: Sequence[str]) -> str:
        """Apply the reply of a hunter that was given the `assigned` units. A unit that the reply
        does not settle goes back to planned, with the reason. A unit that is no longer in progress
        for the hunter is left as it is, and the summary names it. Returns the summary."""
        read, why = _read_units_reply(reply)
        found: dict[str, Candidate] = {}
        text = ""

        def make(old: list[Unit], table: HandleTable) -> _Change:
            nonlocal text
            by_id = {unit["coverage_id"]: unit for unit in old}
            reading = None if read is None else _by_coverage_id(read, table, assigned)
            skipped = {
                coverage_id: _no_longer_owned(by_id.get(coverage_id), agent_id)
                for coverage_id in assigned
                if not _owned(by_id.get(coverage_id), agent_id)
            }
            mine = [coverage_id for coverage_id in assigned if coverage_id not in skipped]
            forced: dict[str, str] = {}
            wanted: list[Mapping[str, Any]] = []
            ignored = 0
            if reading is None:
                forced = dict.fromkeys(mine, "the reply could not be read")
            else:
                counts = {coverage_id: reading.ids.count(coverage_id) for coverage_id in mine}
                for coverage_id in mine:
                    if counts[coverage_id] == 0:
                        forced[coverage_id] = "the reply has no entry for it"
                    elif counts[coverage_id] > 1:
                        forced[coverage_id] = "the reply names it twice"
                wanted = _single(reading, mine)
                ignored = sum(1 for coverage_id in reading.ids if coverage_id not in assigned)
            settled = self._settled(old, by_id, wanted, agent_id, forced)
            if reading is not None:
                found.update(remembered(reading, list(settled.kept.values()), agent_id))
            text = self._summary(
                agent_id,
                table,
                _Applied(settled, reading, found, ignored, skipped, None if reading else why),
            )
            return _Change(settled.units, table, "")

        self._change_ledger(make)
        self._replies.remember(found)
        self.defer_after_limit()
        return text

    def _apply_hunter(self, reading: HunterReply, agent_id: str) -> str:
        if self._hunting is not None and self._hunting.started_late(agent_id):
            raise ValueError(
                f"{agent_id} started after the hunting time was over, so muninn does not apply "
                "its reply as a hunter's"
            )
        found: dict[str, Candidate] = {}
        text = ""

        def make(old: list[Unit], table: HandleTable) -> _Change:
            nonlocal text
            refusal = hunter_refusal(reading, old, agent_id)
            if refusal is not None:
                raise ValueError(refusal)
            by_id = {unit["coverage_id"]: unit for unit in old}
            settled = self._settled(old, by_id, list(reading.entries), agent_id, {})
            found.update(remembered(reading, list(settled.kept.values()), agent_id))
            text = self._summary(agent_id, table, _Applied(settled, reading, found))
            return _Change(settled.units, table, "")

        self._change_ledger(make)
        self._replies.remember(found)
        return text

    def _apply_candidate(self, verdict: Verdict, agent_id: str, *, save: bool) -> str:
        record = verdict_record(verdict)
        fingerprint = record["fingerprint"]

        def make(old: list[Unit], table: HandleTable) -> _Change:
            problems = record_problems(record, old)
            if problems:
                raise ValueError("\n".join(problems))
            now = list(old)
            linked: list[str] = []
            for unit in old:
                if unit.get("status") == "candidate" and fingerprint in (
                    unit.get("result_fingerprints") or []
                ):
                    now = _replaced(
                        now, {unit["coverage_id"]: with_source_check(unit, agent_id, record)}
                    )
                    linked.append(table.handle(unit["coverage_id"]) or "?")
            checks = f"; added a source check to {', '.join(linked)}" if linked else ""
            return _Change(now, table, checks, record)

        return self._change_ledger(make, save=save)

    def _apply_record(self, verdict: Verdict, *, save: bool) -> str:
        if verdict.decision == "verified":
            return f"the record verifier verified the record {verdict.fingerprint}; nothing changed"
        record = verdict.record
        if record is None:
            raise ValueError("the reply has no record to put in place of one")
        return self._change_records(lambda old: self._written(old, record), save=save)

    def _written(self, old: list[Record], record: Record) -> tuple[list[Record], str]:
        problems = record_problems(record, self._units(self._read(LEDGER_FILE)))
        if problems:
            raise ValueError("\n".join(problems))
        now = with_record(old, record)
        return now, _saved(record, len(now))

    def _settled(
        self,
        old: list[Unit],
        by_id: Mapping[str, Unit],
        entries: Sequence[Mapping[str, Any]],
        agent_id: str,
        forced: Mapping[str, str],
    ) -> _Settled:
        changes, back = _results(by_id, entries, agent_id)
        back = {**forced, **back}
        changes = {
            coverage_id: unit for coverage_id, unit in changes.items() if coverage_id not in back
        }
        for coverage_id, why in self._failing(old, changes).items():
            back[coverage_id] = why
            del changes[coverage_id]
        again = {coverage_id: planned_again(by_id[coverage_id]) for coverage_id in back}
        return _Settled(_replaced(old, {**changes, **again}), changes, back)

    def _failing(self, old: list[Unit], changes: Mapping[str, Unit]) -> dict[str, str]:
        """Why each unit of `changes` breaks the validator when it alone is changed in `old`. When
        none does alone but they do together, the validator's text is raised."""
        if not changes:
            return {}
        try:
            together = self._problem(_replaced(old, changes))
        except _UnencodableError as error:
            together = str(error)
        if together is None:
            return {}
        failing: dict[str, str] = {}
        for coverage_id, unit in changes.items():
            try:
                why = self._problem(_replaced(old, {coverage_id: unit}))
            except _UnencodableError as error:
                why = str(error)
            if why is not None:
                failing[coverage_id] = _reason(why)
        if not failing:
            raise ValueError(_reason(together))
        return failing

    def _summary(self, agent_id: str, table: HandleTable, applied: _Applied) -> str:
        settled, reading, unreadable = applied.settled, applied.reading, applied.unreadable
        where = self._replies.path_of(agent_id)
        if unreadable is None:
            lines = [
                f"applied the reply of {agent_id} to "
                f"{plural(len(settled.kept) + len(settled.back), 'unit')}:"
            ]
        else:
            lines = [f"the reply of {agent_id} could not be applied: {unreadable}"]
        by_id = {unit["coverage_id"]: unit for unit in settled.units}
        names = sorted([*settled.kept, *settled.back], key=table.number)
        for coverage_id in names:
            handle = table.handle(coverage_id) or "?"
            if coverage_id in settled.back:
                lines.append(f"{handle} went back to planned: {settled.back[coverage_id]}")
                continue
            unit = by_id[coverage_id]
            lines.append(_unit_result(handle, unit))
        for coverage_id, why in applied.skipped.items():
            handle = table.handle(coverage_id) or shown(coverage_id, SHOWN_ID_CHARACTERS)
            lines.append(f"{handle} was left as it is: {why}")
        if applied.ignored:
            lines.append(
                f"{plural(applied.ignored, 'entry')} for units that were not given to it ignored"
            )
        if reading is not None:
            lines += _reported(reading, applied.found)
        if where is not None:
            lines.append(f"the whole reply is {where}")
        return _capped("\n".join(lines), where)

    def _apply_reply_description(self) -> str:
        if self._hunters_by_muninn:
            return (
                "Apply the last reply of a verifier that you started with spawn_subagent to the "
                "ledger and the records, by the skill's rules. agent_id is the agent_id the "
                "sub-agent was started with. A candidate verifier's reply writes its record to "
                f"{FINDINGS_PATH} and adds a source check to each unit that lists the "
                "fingerprint. A record verifier's replace puts its record in place of the one it "
                "checked, and verified changes nothing. A hunter's reply is refused: a unit is "
                "hunted only through hunt_units. A reply that cannot be applied is refused with "
                "the reason and nothing changes. Returns a short summary."
            )
        return (
            "Apply the last reply of a sub-agent to the ledger and the records, by the skill's "
            "rules. agent_id is the agent_id the sub-agent was started with. A hunter's reply "
            "gives each unit it names its disposition, paths, checks, fingerprints and "
            "unresolved facts; a unit that then breaks the validator goes back to planned, and "
            "the others are applied. A candidate verifier's reply writes its record to "
            f"{FINDINGS_PATH} and adds a source check to each unit that lists the "
            "fingerprint. A record verifier's replace puts its record in place of the one it "
            "checked, and verified changes nothing. A reply that cannot be applied is refused "
            "with the reason and nothing changes. Returns a short summary, with the reply's "
            "uncovered and hardening entries in full."
        )

    def tools(self) -> list[BaseTool]:
        return [
            reply_tool(
                self._watched(self.ledger_overview),
                f"List every unit of {LEDGER_PATH} on one line, with its handle (u1, u2, ...), "
                f"status, owner, wave, fingerprints, number of checks and unresolved facts, and "
                f"every record of {FINDINGS_PATH} on one line. Use it instead of reading the "
                "files.",
            ),
            reply_tool(
                self._watched(self.add_units),
                f"Add units to {LEDGER_PATH}, or make it when it is not there. For each unit "
                "give canonical_refs, the human surface, boundary, subsystem and attack_class, "
                "and starting_paths. muninn makes the coverage_id, fills the evidence fields "
                "empty, and sorts. A unit is planned unless you give another status with its "
                "reason in unresolved. Returns the handle of each new unit.",
            ),
            reply_tool(self._watched(self.apply_reply), self._apply_reply_description()),
            reply_tool(
                self._watched(self.update_unit),
                f"Replace the given fields of one unit of {LEDGER_PATH}. unit is its handle "
                "(u1) or its coverage_id. fields is an object of field names and their new "
                "values, for example status, agent_id, reviewed_paths, local_checks, "
                "result_fingerprints and unresolved. coverage_id and attempts cannot change. "
                "canonical_refs can change only for a unit with no evidence and no attempts; "
                "muninn then makes the new coverage_id and the unit keeps its handle. The ledger "
                "is saved only when the skill's validator accepts it.",
            ),
            reply_tool(
                self._watched(self.reassign_unit),
                "Plan a covered, candidate or blocked unit again: its evidence moves to attempts "
                "with the reason, its wave goes up by 1, and it is planned with no owner. unit is "
                "its handle (u1) or its coverage_id.",
            ),
            reply_tool(
                self._watched(self.put_record),
                f"Add one record to {FINDINGS_PATH}, or replace the record with the same "
                "fingerprint, keeping the records in fingerprint order. The record must be one "
                "the skill's validator accepts, not confirmed, and its fingerprint must be listed "
                "in result_fingerprints of a unit, in its current state or an archived attempt.",
            ),
            reply_tool(
                self._watched(self.remove_record),
                f"Delete the record with this fingerprint from {FINDINGS_PATH}.",
            ),
        ]

    def _watched(self, function: Callable[..., str]) -> Callable[..., str]:
        """`function` with the limit applied before it: planned units are deferred when the
        hunting time is over. Nothing changes the ledger after the reply is made, so the reply
        always matches the ledger at that moment."""

        @functools.wraps(function)
        def watched(**kwargs: object) -> str:
            self.defer_after_limit()
            return function(**kwargs)

        return watched

    def _holder(self, coverage_id: str) -> str | None:
        with self._holding_lock:
            return self._holding.get(coverage_id)

    def _derived_coverage_id(self, refs: dict[str, str]) -> str:
        try:
            return self._scripts.coverage_id(refs)
        except ValueError as error:
            raise ValueError(f"canonical_refs: {error}") from error

    def _coverage_id(self, number: int, spec: NewUnit) -> str:
        try:
            return self._scripts.coverage_id(spec.canonical_refs.model_dump(exclude_none=True))
        except ValueError as error:
            raise ValueError(f"unit {number} of this call: {error}") from error

    def _named(self, name: str, units: list[Unit], table: HandleTable) -> tuple[str, str]:
        if not units:
            raise ValueError(f"there is no coverage unit yet; add_units makes {LEDGER_FILE}")
        coverage_id = table.resolve(name, units)
        return coverage_id, table.handle(coverage_id) or "?"

    def _change_ledger(
        self, make: Callable[[list[Unit], HandleTable], _Change], *, save: bool = True
    ) -> str:
        """Change the ledger, and the records when the change has one, as `make` says. With
        `save` false, every check runs and nothing is written."""
        reply = ""

        def transform(text: str) -> str:
            nonlocal reply
            units = self._units(text)
            before = self._table()
            change = make(units, before.with_units(units))
            kept = sorted(change.units, key=lambda unit: str(unit["coverage_id"]))
            made = _dump(kept)
            self._validate(LEDGER_FILE, made, self._scripts.validate_coverage_ledger)
            records = self._peer(FINDINGS_FILE)
            if records is not None:
                problems = fingerprint_problems(records, kept, complete=False)
                if problems:
                    raise ValueError(
                        "\n".join(problems)
                        + "\nRemove the record with remove_record, or keep its fingerprint in a "
                        "unit."
                    )
            reply = change.reply
            saved: str | None = None
            if change.record is not None:
                now = with_record(self._records(self._read(FINDINGS_FILE)), change.record)
                saved = _dump(now)
                self._validate(FINDINGS_FILE, saved, self._scripts.validate_findings)
                reply = _saved(change.record, len(now)) + reply
            if not save:
                raise _UnsavedError
            if change.table != before:
                self._save_table(change.table)
            if saved is not None:
                records_text: str = saved
                self._folders.rewrite_file(FINDINGS_PATH, lambda _: records_text, create=True)
            return made

        with contextlib.suppress(_UnsavedError):
            self._folders.rewrite_file(LEDGER_PATH, transform, create=True)
        return reply

    def _change_records(
        self, make: Callable[[list[Record]], tuple[list[Record], str]], *, save: bool = True
    ) -> str:
        reply = ""

        def transform(text: str) -> str:
            nonlocal reply
            records, reply = make(self._records(text))
            made = _dump(records)
            self._validate(FINDINGS_FILE, made, self._scripts.validate_findings)
            if not save:
                raise _UnsavedError
            return made

        with contextlib.suppress(_UnsavedError):
            self._folders.rewrite_file(FINDINGS_PATH, transform, create=True)
        return reply

    def _run(self, name: str, text: str, validate: Callable[[Path], ScriptRun]) -> ScriptRun:
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            raise _UnencodableError(
                f"the new {name} holds text that cannot be written as UTF-8"
            ) from None
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / name
            path.write_text(text, encoding="utf-8", newline="")
            run = validate(path)
        if run.did_not_run:
            raise ToolUnavailableError(run.output.strip())
        return run

    def _validate(self, name: str, text: str, validate: Callable[[Path], ScriptRun]) -> None:
        run = self._run(name, text, validate)
        if not run.passed:
            output = run.output.strip()
            if len(output) > MAX_VALIDATOR_CHARACTERS:
                left = len(output) - MAX_VALIDATOR_CHARACTERS
                output = f"{output[:MAX_VALIDATOR_CHARACTERS]}\n[{left} more characters left out]"
            raise ValueError(
                f"nothing was saved: the new {name} does not pass the skill's validator "
                f"(exit code {run.exit_code}):\n{output}"
            )

    def _problem(self, units: list[Unit]) -> str | None:
        """The validator's output for the ledger with these units, or None when it passes."""
        kept = sorted(units, key=lambda unit: str(unit["coverage_id"]))
        run = self._run(LEDGER_FILE, _dump(kept), self._scripts.validate_coverage_ledger)
        return None if run.passed else run.output.strip()

    def _read(self, name: str) -> str:
        path = self._output / name
        if not path.is_file() or path.is_symlink():
            return ""
        return path.read_text(encoding="utf-8", newline="")

    def _peer(self, name: str) -> list[Any] | None:
        try:
            parsed = json.loads(self._read(name) or "[]")
        except ValueError:
            return None
        return parsed if isinstance(parsed, list) else None

    def _units(self, text: str) -> list[Unit]:
        parsed = _parse(text, LEDGER_FILE)
        if not all(
            isinstance(unit, dict) and isinstance(unit.get("coverage_id"), str) for unit in parsed
        ):
            raise ValueError(f"{LEDGER_FILE} holds an entry that is not a unit with a coverage_id")
        return parsed

    def _records(self, text: str) -> list[Record]:
        parsed = _parse(text, FINDINGS_FILE)
        if not all(isinstance(record, dict) for record in parsed):
            raise ValueError(f"{FINDINGS_FILE} holds an entry that is not an object")
        return parsed

    def _table(self) -> HandleTable:
        if not self._handles.is_file():
            return HandleTable()
        try:
            data = json.loads(self._handles.read_text(encoding="utf-8"))
        except ValueError:
            data = None
        return HandleTable.from_json(data)

    def _save_table(self, table: HandleTable) -> None:
        self._handles.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._handles.with_name(f".muninn-write-{uuid4().hex}.tmp")
        try:
            temporary.write_text(json.dumps(table.to_json()), encoding="utf-8")
            temporary.replace(self._handles)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise


class _UnencodableError(ValueError):
    pass


class _UnsavedError(Exception):
    """Every check of a change passed, and the change is not to be written."""


def _parse(text: str, name: str) -> list[Any]:
    if not text.strip():
        return []
    try:
        parsed = json.loads(text)
    except ValueError as error:
        raise ValueError(
            f"{name} is not valid JSON, so muninn cannot change it ({error})"
        ) from error
    if not isinstance(parsed, list):
        raise ValueError(  # noqa: TRY004
            f"{name} is not a JSON array, so muninn cannot change it"
        )
    return parsed


def _saved(record: Record, count: int) -> str:
    return (
        f"saved the {record.get('verdict')} record {record['fingerprint']}; "
        f"{FINDINGS_FILE} has {plural(count, 'record')}"
    )


def _dump(entries: list[Any]) -> str:
    return json.dumps(entries, indent=2, ensure_ascii=False)


def _planned(units: list[Unit], table: HandleTable) -> list[PlannedUnit]:
    """The units that are planned, in the order of their handles, which is the order the agent
    added them in."""
    planned = [unit for unit in units if unit.get("status") == "planned"]
    planned.sort(key=lambda unit: table.number(unit["coverage_id"]))
    return [
        PlannedUnit(unit["coverage_id"], table.handle(unit["coverage_id"]) or "?", unit)
        for unit in planned
    ]


def _one(units: list[Unit], coverage_id: str) -> Unit:
    return next(unit for unit in units if unit["coverage_id"] == coverage_id)


def _constant(constant: str) -> object:
    raise ValueError(f"{constant} is not a JSON value")


def _replaced(units: Sequence[Unit], changes: Mapping[str, Unit]) -> list[Unit]:
    return [changes.get(unit["coverage_id"], unit) for unit in units]


def _read_units_reply(reply: str) -> tuple[HunterReply | None, str]:
    """The reply of a hunter that was given units, or why it cannot be read."""
    try:
        value = json.loads(reply, parse_constant=_constant)
    except (ValueError, RecursionError) as error:
        return None, f"the reply is not valid JSON ({error})"
    try:
        return read_hunter(value), ""
    except ValueError as error:
        return None, str(error)


def _by_coverage_id(
    reading: HunterReply, table: HandleTable, assigned: Sequence[str]
) -> HunterReply:
    """The reply with the handle of an assigned unit, in an entry's coverage_id, read as that
    unit's coverage ID. The handle of any other unit is left as it is."""
    names = {
        handle: coverage_id for coverage_id in assigned if (handle := table.handle(coverage_id))
    }
    if not any(entry["coverage_id"] in names for entry in reading.entries):
        return reading
    entries = tuple(
        {**entry, "coverage_id": names.get(entry["coverage_id"], entry["coverage_id"])}
        for entry in reading.entries
    )
    return replace(reading, entries=entries)


def _single(reading: HunterReply, assigned: Sequence[str]) -> list[Mapping[str, Any]]:
    """The entries of the assigned units that the reply names exactly once."""
    return [
        entry
        for entry in reading.entries
        if entry["coverage_id"] in assigned and reading.ids.count(entry["coverage_id"]) == 1
    ]


def _results(
    by_id: Mapping[str, Unit], entries: Sequence[Mapping[str, Any]], agent_id: str
) -> tuple[dict[str, Unit], dict[str, str]]:
    """Each unit with the result of its entry, and why an entry cannot be copied into its unit."""
    changes: dict[str, Unit] = {}
    wrong: dict[str, str] = {}
    for entry in entries:
        coverage_id = entry["coverage_id"]
        if coverage_id not in by_id:
            continue
        try:
            changes[coverage_id] = with_result(by_id[coverage_id], entry, agent_id)
        except ValueError as error:
            wrong[coverage_id] = str(error)
    return changes, wrong


def _owned(unit: Unit | None, agent_id: str) -> bool:
    return (
        unit is not None
        and unit.get("status") == "in_progress"
        and unit.get("agent_id") == agent_id
    )


def _no_longer_owned(unit: Unit | None, agent_id: str) -> str:
    if unit is None:
        return "it is no longer in the ledger"
    owner = unit.get("agent_id") or "no one"
    return f"it is {unit.get('status')} with {owner}, not in progress for {agent_id}"


def _reason(output: str) -> str:
    """The validator's complaints in a few words: its first two ERROR lines, without the position
    of the unit in the file."""
    errors = _VALIDATOR_ERROR.findall(output)
    lines = errors[:2] or [line for line in output.splitlines() if line.strip()][:1]
    return shown("; ".join(lines), MAX_REASON_CHARACTERS)


def _unit_result(handle: str, unit: Unit) -> str:
    line = f"{handle} {unit.get('status')}"
    fingerprints = [str(entry) for entry in unit.get("result_fingerprints") or []]
    if fingerprints:
        extra = len(fingerprints) - MAX_SHOWN_FINGERPRINTS
        listed = ", ".join(fingerprints[:MAX_SHOWN_FINGERPRINTS]) + (
            f" +{extra}" if extra > 0 else ""
        )
        line += f" (fp: {listed})"
    if unit.get("unresolved"):
        line += f", {len(unit['unresolved'])} unresolved"
    return line


def _reported(reading: HunterReply, found: Mapping[str, Candidate]) -> list[str]:
    """The candidates to validate, and the uncovered and hardening entries in full: the main agent
    decides what to do with them."""
    lines: list[str] = []
    if found:
        names = sorted(found)
        extra = len(names) - MAX_SHOWN_FINGERPRINTS
        listed = ", ".join(names[:MAX_SHOWN_FINGERPRINTS]) + (f" +{extra}" if extra > 0 else "")
        lines.append(f"candidates to validate: {listed}")
    if reading.uncovered:
        lines.append(f"uncovered ({len(reading.uncovered)}):")
        lines += [json.dumps(entry, ensure_ascii=False) for entry in reading.uncovered]
    if reading.hardening:
        lines.append(f"hardening ({len(reading.hardening)}):")
        lines += [
            f"- {entry if isinstance(entry, str) else json.dumps(entry, ensure_ascii=False)}"
            for entry in reading.hardening
        ]
    return lines


def _capped(text: str, where: str | None) -> str:
    if len(text) <= MAX_REPORTED_CHARACTERS:
        return text
    left = len(text) - MAX_REPORTED_CHARACTERS
    whole = f"; the whole reply is {where}" if where else ""
    return f"{text[:MAX_REPORTED_CHARACTERS]}\n[{left} more characters left out{whole}]"
