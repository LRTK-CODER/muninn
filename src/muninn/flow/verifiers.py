import json
import threading
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from muninn.core.audit import fingerprint_problems, open_work
from muninn.core.ledger import SHOWN_ID_CHARACTERS, Record, Unit, shown
from muninn.core.models import SubagentRole
from muninn.core.replies import ReplyKind, Verdict, read_hunter, read_verdict, reply_kind
from muninn.core.results import plural
from muninn.flow.audit_check import read_units_and_records
from muninn.flow.folders import Attached, Attachment, reply_tool
from muninn.flow.ledger_tools import MAX_REASON_CHARACTERS, MAX_REPORTED_CHARACTERS, LedgerTools
from muninn.flow.replies import Replies, loads_strict
from muninn.flow.together import Together

VERIFY_CANDIDATES = "verify_candidates"
CANDIDATE_VERIFIER = "candidate-verifier"
RECORD_VERIFIER = "record-verifier"
RECORD_VERDICTS = ("needs_validation", "confirmed")
MAX_SHOWN_FINGERPRINTS = 10
LEFT_OUT_CHARACTERS = 80
MAX_REFUSED_FINGERPRINTS = 5


class Kind(StrEnum):
    """How the reply of one verifier ended, in the order the summary counts them."""

    APPLIED = "applied"
    VERIFIED = "verified"
    REPLACEMENT = "replacement"
    OTHER_FINGERPRINT = "other fingerprint"
    REFUSED = "refused"
    UNREADABLE = "unreadable"
    FAILED = "failed"
    DECLINED = "declined"


@dataclass(frozen=True, slots=True)
class Target:
    """A fingerprint to verify, and the text muninn adds to the shared prompt for it."""

    fingerprint: str
    material: str


@dataclass(frozen=True, slots=True)
class Outcome:
    """What one verifier did: what it decided when its reply could be read, whether muninn applied
    it, why not when it did not, and where the reply is kept."""

    fingerprint: str
    agent_id: str
    kind: Kind
    decision: str | None = None
    reason: str | None = None
    path: str | None = None


_STATUS: Mapping[Kind, str] = {
    Kind.APPLIED: "applied",
    Kind.VERIFIED: "verified, nothing to change",
    Kind.REPLACEMENT: "not applied, replacement: {reason}",
    Kind.OTHER_FINGERPRINT: "not applied, {reason}",
    Kind.REFUSED: "not applied, refused: {reason}",
    Kind.UNREADABLE: "not applied, unreadable: {reason}",
    Kind.FAILED: "failed: {reason}",
    Kind.DECLINED: "declined by the API: {reason}",
}
_NOTES: Mapping[Kind, str] = {
    Kind.REPLACEMENT: (
        "A replacement is in the reply at the path of its line. Apply it with apply_reply and "
        "that agent_id when it does not change what the record means. When it does, give it to a "
        "fresh verifier, as the skill says."
    ),
    Kind.OTHER_FINGERPRINT: (
        "A reply about another fingerprint is applied to nothing. Read it at the path of its "
        "line, as the skill says."
    ),
    Kind.DECLINED: (
        "A verifier the API declined is not run again by muninn: a fresh verifier would be sent "
        "the same task."
    ),
}
_RETRY = (Kind.REFUSED, Kind.UNREADABLE, Kind.FAILED)
_QUIET = (Kind.APPLIED, Kind.VERIFIED)
_EXPECTED: Mapping[ReplyKind, str] = {
    ReplyKind.CANDIDATE_VERIFIER: (
        "it needs a decision of confirmed, needs_validation or rejected, and a record"
    ),
    ReplyKind.RECORD_VERIFIER: "it needs the decision verified or replace",
}


def summary(tool: str, outcomes: Sequence[Outcome], notes: Sequence[str] = ()) -> str:
    """One line with the counts, one line for each outcome in the order given, and a note for each
    kind of outcome that needs the main agent to act. The lines are cut to what the other tools of
    the ledger report, and the notes stay. A cut leaves out the lines of applied and verified
    outcomes first."""
    counts = Counter(outcome.kind for outcome in outcomes)
    head = f"{tool}: {plural(len(outcomes), 'verifier')} ran: " + ", ".join(
        f"{counts[kind]} {kind.value}" for kind in Kind if counts[kind]
    )
    tail = [_NOTES[kind] for kind in Kind if kind in _NOTES and counts[kind]]
    retry = [outcome.fingerprint for outcome in outcomes if outcome.kind in _RETRY]
    if retry:
        extra = len(retry) - MAX_SHOWN_FINGERPRINTS
        listed = ", ".join(retry[:MAX_SHOWN_FINGERPRINTS]) + (f" +{extra}" if extra > 0 else "")
        tail.append(f"To run a fresh verifier for these, call {tool} again with only: {listed}")
    tail += [f"muninn: {note}" for note in notes]
    room = MAX_REPORTED_CHARACTERS - len("\n".join([head, *tail])) - LEFT_OUT_CHARACTERS
    lines = _fit(outcomes, room)
    return "\n".join([head, *lines, *tail])


def _fit(outcomes: Sequence[Outcome], room: int) -> list[str]:
    """The lines of the outcomes in the order given when they fit in `room` characters. When they
    do not, the lines that need no action go first, with one line that counts them by kind. The
    lines of the other kinds stay, and are cut from the end only when they do not fit either."""
    lines = [_line(outcome) for outcome in outcomes]
    if sum(len(line) + 1 for line in lines) <= room:
        return lines
    left = Counter(outcome.kind for outcome in outcomes if outcome.kind in _QUIET)
    marker = "left out, no action needed: " + ", ".join(
        f"{left[kind]} {kind.value}" for kind in Kind if left[kind]
    )
    room -= len(marker) + 1
    needed = [
        line for outcome, line in zip(outcomes, lines, strict=True) if outcome.kind not in _QUIET
    ]
    kept: list[str] = []
    for line in needed:
        room -= len(line) + 1
        if room < 0:
            kept.append(f"and {len(needed) - len(kept)} more lines left out")
            break
        kept.append(line)
    return [*kept, marker] if left else kept


def _line(outcome: Outcome) -> str:
    status = _STATUS[outcome.kind].format(reason=outcome.reason or "")
    return (
        f"{outcome.fingerprint} | {outcome.agent_id} | {outcome.decision or 'no decision'} | "
        f"{status} | {outcome.path or 'no reply kept'}"
    )


def candidate_targets(
    units: Sequence[Unit],
    open_fingerprints: Sequence[str],
    wanted: Sequence[str],
    replies: Replies,
) -> list[Target]:
    """The candidates to verify, in fingerprint order. With no `wanted`, these are the
    `open_fingerprints`: what the stop gate calls open. Otherwise they are `wanted`, also when a
    record exists, and a fingerprint that no unit lists, live or archived, refuses all of them."""
    if not wanted:
        names = sorted(open_fingerprints)
    else:
        names = sorted(set(wanted))
        unknown = [name for name in names if _unlisted(name, units)]
        if unknown:
            raise ValueError(
                f"no unit of the coverage ledger lists {_named(unknown)}, in its state now or in "
                "an archived attempt, so no verifier started; give fingerprints that a unit lists"
            )
    return [Target(name, _candidate_material(name, units, replies)) for name in names]


def _named(names: Sequence[str]) -> str:
    extra = len(names) - MAX_REFUSED_FINGERPRINTS
    listed = ", ".join(
        repr(shown(name, SHOWN_ID_CHARACTERS)) for name in names[:MAX_REFUSED_FINGERPRINTS]
    )
    return listed + (f" and {extra} more" if extra > 0 else "")


def _unlisted(fingerprint: str, units: Sequence[Unit]) -> bool:
    return bool(fingerprint_problems([{"fingerprint": fingerprint}], list(units), complete=False))


def record_targets(records: Sequence[Record], wanted: Sequence[str]) -> list[Target]:
    """The records to verify, in fingerprint order. With no `wanted`, these are the records whose
    verdict is needs_validation or confirmed. Otherwise they are the records of `wanted`, and a
    fingerprint with no record refuses all of them."""
    by_fingerprint = {
        record["fingerprint"]: record
        for record in records
        if isinstance(record.get("fingerprint"), str)
    }
    if not wanted:
        names = sorted(
            name
            for name, record in by_fingerprint.items()
            if record.get("verdict") in RECORD_VERDICTS
        )
    else:
        names = sorted(set(wanted))
        missing = [name for name in names if name not in by_fingerprint]
        if missing:
            raise ValueError(
                f"findings.json has no record with fingerprint {_named(missing)}, so no verifier "
                "started"
            )
    return [Target(name, _record_material(by_fingerprint[name])) for name in names]


def _record_material(record: Record) -> str:
    return f"muninn adds the record {record['fingerprint']} of findings.json:\n{_json(record)}"


@dataclass(frozen=True, slots=True)
class _Listing:
    """What a unit, or an archived attempt of it, holds for a fingerprint: the unit, its state, its
    owner and what its owner checked."""

    coverage_id: str
    state: str
    agent_id: str | None
    reviewed_paths: Sequence[Any]
    checks: Sequence[Any]


def _candidate_material(fingerprint: str, units: Sequence[Unit], replies: Replies) -> str:
    listings = _listings(fingerprint, units)
    lines = [f"muninn adds the material of the candidate {fingerprint}."]
    if listings:
        lines.append("\nUnits of the coverage ledger that list it:")
    for listing in listings:
        owner = listing.agent_id or "no one"
        lines.append(f"- unit {listing.coverage_id}, {listing.state}, owner {owner}")
        lines.append(f"  reviewed_paths: {json.dumps(listing.reviewed_paths, ensure_ascii=False)}")
        lines.append(f"  checks: {json.dumps(listing.checks, ensure_ascii=False)}")
    owners = list(dict.fromkeys(listing.agent_id for listing in listings if listing.agent_id))
    lines.append("")
    for owner in owners:
        entry = _entry(replies.read(owner), fingerprint)
        if entry is not None:
            lines.append(f"The candidate entry in the reply of {owner} ({replies.path_of(owner)}):")
            lines.append(_json(entry))
            return "\n".join(lines)
    lines.append(
        "muninn found no entry for this candidate in the kept reply of "
        + (", ".join(owners) if owners else "an owner of these units")
        + "."
    )
    return "\n".join(lines)


def _listings(fingerprint: str, units: Sequence[Unit]) -> list[_Listing]:
    """The units that list the fingerprint now. When none does, the archived attempts that list
    it. The checks a unit holds that its owner did not make, such as a verifier's source check, are
    left out: a verifier gets no other verifier's conclusion."""
    live = [
        _Listing(
            unit["coverage_id"],
            str(unit.get("status")),
            _owner(unit),
            unit.get("reviewed_paths") or [],
            _own_checks(unit),
        )
        for unit in units
        if fingerprint in (unit.get("result_fingerprints") or [])
    ]
    if live:
        return live
    return [
        _Listing(
            unit["coverage_id"],
            f"{attempt.get('status')}, archived attempt",
            _owner(attempt),
            attempt.get("reviewed_paths") or [],
            _own_checks(attempt),
        )
        for unit in units
        for attempt in unit.get("attempts") or []
        if isinstance(attempt, dict) and fingerprint in (attempt.get("result_fingerprints") or [])
    ]


def _owner(entry: Mapping[str, Any]) -> str | None:
    owner = entry.get("agent_id")
    return owner if isinstance(owner, str) else None


def _own_checks(entry: Mapping[str, Any]) -> list[Any]:
    owner = _owner(entry)
    return [
        check
        for check in entry.get("local_checks") or []
        if owner is None or not isinstance(check, dict) or check.get("agent_id") == owner
    ]


def _entry(reply: str | None, fingerprint: str) -> object | None:
    """The candidate of a hunter's reply with this fingerprint, or None."""
    if reply is None:
        return None
    try:
        hunter = read_hunter(loads_strict(reply))
    except (ValueError, RecursionError):
        return None
    return next(
        (
            candidate
            for candidate in hunter.candidates
            if isinstance(candidate, dict) and candidate.get("fingerprint") == fingerprint
        ),
        None,
    )


def _json(value: object) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False)


@dataclass(frozen=True, slots=True)
class _Read:
    verdict: Verdict
    reason: str


def _read(reply: str | None, kind: ReplyKind) -> _Read | str:
    """The verdict of a verifier's reply of this kind and the reason it gave, or why the reply
    cannot be read as one."""
    if reply is None:
        return "no reply was kept"
    try:
        value = loads_strict(reply)
    except (ValueError, RecursionError):
        return "the reply is not one JSON value"
    if reply_kind(value) is not kind:
        return f"the reply does not read as a {kind.value}'s: {_EXPECTED[kind]}"
    try:
        verdict = read_verdict(value)
    except ValueError as error:
        return str(error)
    reason = value.get("reason") if isinstance(value, dict) else None
    return _Read(verdict, reason if isinstance(reason, str) else "")


class Started(Protocol):
    """What a sub-agent that muninn started returned: the text for the main agent, and whether it
    reports a sub-agent that did not start or did not finish, and whether the API declined its
    call."""

    @property
    def text(self) -> str: ...

    @property
    def failed(self) -> bool: ...

    @property
    def was_declined(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class ReplyCheck:
    """What a verifier's reply must be like: the shape, as text for the verifier, and the function
    that says why a reply does not fit it, or None when the reply can be used."""

    shape: str
    misfit: Callable[[str], str | None]


class Subagents(Protocol):
    def pick_ids(self, prefix: str, number: int) -> list[str]:
        """The next free `<prefix>-<n>` agent IDs, held until the sub-agent that gets one starts
        with `start_verifier`."""
        ...

    def attach(self, attachments: Sequence[Attachment]) -> Attached:
        """The text of the attachments. Raises ValueError for one muninn cannot attach."""
        ...

    def start_verifier(
        self, role: SubagentRole, message: str, agent_id: str, check: ReplyCheck
    ) -> Started:
        """Run a sub-agent whose reply must be one JSON value from the first reply, and that
        `check` finds fit. A reply that it does not fit goes back to the sub-agent."""
        ...


def _candidate_shape(fingerprint: str) -> str:
    return (
        "Return exactly one JSON object and no surrounding prose, with no code fence:\n"
        '{"decision": "confirmed|needs_validation|rejected", "record": {...}}\n'
        "where record exactly matches the decision's verdict branch of the schema. A corrected "
        "record replaces the hunter's wording. Preserve the fingerprint "
        f"{json.dumps(fingerprint)} for the same source-derived root cause.\n"
        "muninn refuses a confirmed record in this audit, because no code runs here. Do not "
        "execute: retain the exact missing capability as a needs_validation blocker, or give "
        "rejected when the source refutes the trace."
    )


def _record_shape(fingerprint: str) -> str:
    verified = json.dumps({"decision": "verified", "fingerprint": fingerprint})
    return (
        "Return exactly one JSON object and no surrounding prose, with no code fence, either:\n"
        f"{verified}\n"
        '{"decision": "replace", "reason": "...", "record": {...}}\n'
        "A replacement record matches its confirmed, needs_validation or rejected schema branch "
        f"and keeps the fingerprint {json.dumps(fingerprint)} for the same root cause."
    )


def _candidate_misfit(
    reply: str, fingerprint: str, ledger: LedgerTools, agent_id: str
) -> str | None:
    """Why the reply of a candidate verifier is not one muninn can use: it is not of the shape, or
    the ledger would refuse its record. A reply about another fingerprint is left to the summary."""
    read = _read(reply, ReplyKind.CANDIDATE_VERIFIER)
    if isinstance(read, str):
        return read
    if read.verdict.fingerprint != fingerprint:
        return None
    return ledger.reply_problem(reply, agent_id)


def _record_misfit(reply: str, fingerprint: str, ledger: LedgerTools, agent_id: str) -> str | None:
    """Why the reply of a record verifier is not one muninn can use: it is not of the shape, or it
    replaces the record with no reason, or the ledger would refuse the replacement. A reply about
    another fingerprint is left to the summary."""
    read = _read(reply, ReplyKind.RECORD_VERIFIER)
    if isinstance(read, str):
        return read
    if read.verdict.fingerprint != fingerprint:
        return None
    return _replacement_problem(read, reply, ledger, agent_id)


def _replacement_problem(read: _Read, reply: str, ledger: LedgerTools, agent_id: str) -> str | None:
    """Why a replace of a record verifier cannot be used: it has no reason, or the ledger would
    refuse its record in place of the one checked. None for a verified."""
    if read.verdict.decision != "replace":
        return None
    if not read.reason.strip():
        return "a replace needs a reason that is a non-empty string"
    return ledger.reply_problem(reply, agent_id)


@dataclass(frozen=True, slots=True)
class _Tool:
    """A verifier tool: its name, the role and ID prefix of its verifiers, the text for no target,
    the text that gives a verifier the shape of its reply for a target's fingerprint, and the
    function that says why a reply of that shape cannot be used, given the reply, the target's
    fingerprint, the ledger and the verifier's ID."""

    name: str
    role: SubagentRole
    prefix: str
    nothing: str
    shape: Callable[[str], str]
    misfit: Callable[[str, str, LedgerTools, str], str | None]


_CANDIDATES = _Tool(
    VERIFY_CANDIDATES,
    "general",
    CANDIDATE_VERIFIER,
    "no fingerprint that a unit lists is without a record, so no verifier started",
    _candidate_shape,
    _candidate_misfit,
)
_RECORDS = _Tool(
    "verify_records",
    "research",
    RECORD_VERIFIER,
    "no record has the verdict needs_validation or confirmed, so no verifier started",
    _record_shape,
    _record_misfit,
)


@dataclass(frozen=True, slots=True)
class _Ran:
    target: Target
    agent_id: str
    started: Started


class VerifyArguments(BaseModel):
    prompt: str = Field(
        description="The task every verifier gets, as the skill's verifier prompt says. muninn "
        "adds the material of each target after it."
    )
    attachments: list[Attachment] = Field(
        default_factory=list,
        description="Files, or line ranges of files, whose text muninn appends once to the "
        "prompt of every verifier, as spawn_subagent does.",
    )
    fingerprints: list[str] | None = Field(
        default=None,
        description="The fingerprints to verify. Leave it out, or give an empty list, to verify "
        "every target. Give fingerprints only to run those again with a fresh verifier.",
    )


class Verifiers:
    """The tools that start the verifiers of an audit whose ledger muninn keeps, all with one call,
    and run them together: no more than `limit` at once, the limit of the sub-agents of the node.

    Each verifier goes down the same path as a sub-agent that spawn_subagent starts, so its
    conversation, its cost and its kept reply are as for any other. muninn decides no verdict: it
    applies what `apply_reply` applies, and reports the rest. Like the tools of the ledger, each
    call first defers the planned units when the hunting time of the audit is over.
    """

    def __init__(
        self,
        output: Path,
        replies: Replies,
        ledger: LedgerTools,
        subagents: Subagents,
        limit: int,
    ) -> None:
        self._output = output
        self._replies = replies
        self._ledger = ledger
        self._subagents = subagents
        self._together = Together(limit)
        self._call = threading.Lock()

    def verify_candidates(
        self,
        prompt: str,
        attachments: list[Attachment] | None = None,
        fingerprints: list[str] | None = None,
    ) -> str:
        with self._call:
            self._ledger.defer_after_limit()
            units, records = read_units_and_records(self._output)
            open_fingerprints = [
                found.fingerprint
                for found in open_work(units, records, architecture=True).fingerprints
            ]
            targets = candidate_targets(units, open_fingerprints, fingerprints or [], self._replies)
            return self._verify(
                _CANDIDATES,
                targets,
                given=bool(fingerprints),
                prompt=prompt,
                attachments=attachments,
                judge=self._candidate_outcome,
            )

    def verify_records(
        self,
        prompt: str,
        attachments: list[Attachment] | None = None,
        fingerprints: list[str] | None = None,
    ) -> str:
        with self._call:
            self._ledger.defer_after_limit()
            _, records = read_units_and_records(self._output)
            targets = record_targets(records, fingerprints or [])
            return self._verify(
                _RECORDS,
                targets,
                given=bool(fingerprints),
                prompt=prompt,
                attachments=attachments,
                judge=self._record_outcome,
            )

    def tools(self) -> list[BaseTool]:
        shared = (
            "Takes one prompt, attachments and optionally fingerprints, starts one verifier for "
            "each target, runs them together, and returns one summary with a line for each: the "
            "fingerprint, the verifier's agent_id, its decision, whether muninn applied its reply "
            "or why not, and the path of its reply. muninn adds each target's own material to the "
            "prompt, with the shape of the reply the verifier must give, so the prompt need not "
            "state it. muninn decides no verdict. A reply that is not one JSON value of that "
            "shape, or whose record muninn could not save, goes back to its verifier with the "
            "reason, up to two times, and is reported when it is still wrong."
        )
        return [
            reply_tool(
                self.verify_candidates,
                "Start a general verifier for each fingerprint that a unit lists with no record, "
                "or for the fingerprints you give, also when a record exists. A target's material "
                "is the checks of the units that list it and its entry in its hunter's reply. A "
                "reply that gives the target's fingerprint is applied by the rules of "
                f"apply_reply; one with another fingerprint is not. {shared}",
                VerifyArguments,
            ),
            reply_tool(
                self.verify_records,
                "Start a research verifier for each record of findings.json whose verdict is "
                "needs_validation or confirmed, or for the records of the fingerprints you give. "
                "A target's material is its record. verified changes nothing and replace is not "
                f"applied: you decide, as the skill says. {shared}",
                VerifyArguments,
            ),
        ]

    def _verify(  # noqa: PLR0913
        self,
        tool: _Tool,
        targets: Sequence[Target],
        *,
        given: bool,
        prompt: str,
        attachments: Sequence[Attachment] | None,
        judge: Callable[[_Ran], Outcome],
    ) -> str:
        """Start a verifier for each target and summarize. Unless the caller named fingerprints, a
        target whose verifier the API declined earlier in this audit is left out, and the reply
        says so."""
        declined = frozenset() if given else self._ledger.declined_verifiers(tool.name)
        left = [target.fingerprint for target in targets if target.fingerprint in declined]
        targets = [target for target in targets if target.fingerprint not in declined]
        notes = _left_out(left)
        if not targets:
            if not notes:
                return tool.nothing
            return "\n".join([f"{tool.name}: no verifier ran", *(f"muninn: {n}" for n in notes)])
        attached = self._subagents.attach(attachments or [])
        ids = self._subagents.pick_ids(tool.prefix, len(targets))
        ran = self._start_all(
            tool,
            [(target, agent_id) for target, agent_id in zip(targets, ids, strict=True)],
            prompt + attached.text,
        )
        outcomes = [
            _failed(item, self._replies) if item.started.failed else judge(item) for item in ran
        ]
        return summary(tool.name, outcomes, [*attached.notes, *notes])

    def _start_all(
        self, tool: _Tool, jobs: Sequence[tuple[Target, str]], shared: str
    ) -> list[_Ran]:
        def work(job: tuple[Target, str]) -> _Ran:
            target, agent_id = job
            fingerprint = target.fingerprint
            shape = tool.shape(fingerprint)
            check = ReplyCheck(
                shape, lambda reply: tool.misfit(reply, fingerprint, self._ledger, agent_id)
            )
            message = (
                f"{shared}\n\n{target.material}\n\nmuninn adds the shape of your reply:\n{shape}"
            )
            started = self._subagents.start_verifier(tool.role, message, agent_id, check)
            if started.was_declined:
                self._ledger.remember_declined_verifiers(tool.name, [fingerprint])
            return _Ran(target, agent_id, started)

        return self._together.run(jobs, work)

    def _candidate_outcome(self, ran: _Ran) -> Outcome:
        read = self._read_reply(ran, ReplyKind.CANDIDATE_VERIFIER)
        if isinstance(read, Outcome):
            return read
        fingerprint, agent_id = ran.target.fingerprint, ran.agent_id
        decision, path = read.verdict.decision, self._replies.path_of(agent_id)
        try:
            self._ledger.apply_reply(agent_id)
        except ValueError as error:
            return Outcome(fingerprint, agent_id, Kind.REFUSED, decision, _cut(str(error)), path)
        return Outcome(fingerprint, agent_id, Kind.APPLIED, decision, path=path)

    def _record_outcome(self, ran: _Ran) -> Outcome:
        read = self._read_reply(ran, ReplyKind.RECORD_VERIFIER)
        if isinstance(read, Outcome):
            return read
        fingerprint, agent_id = ran.target.fingerprint, ran.agent_id
        decision, path = read.verdict.decision, self._replies.path_of(agent_id)
        if decision == "verified":
            return Outcome(fingerprint, agent_id, Kind.VERIFIED, decision, path=path)
        problem = _replacement_problem(
            read, self._replies.read(agent_id) or "", self._ledger, agent_id
        )
        if problem is not None:
            return Outcome(fingerprint, agent_id, Kind.REFUSED, decision, _cut(problem), path)
        return Outcome(fingerprint, agent_id, Kind.REPLACEMENT, decision, _cut(read.reason), path)

    def _read_reply(self, ran: _Ran, kind: ReplyKind) -> _Read | Outcome:
        """The kept reply of a verifier read as the verdict of this kind about its own target, or
        the outcome that says why it cannot be: it does not read, or it is about another
        fingerprint."""
        fingerprint, agent_id = ran.target.fingerprint, ran.agent_id
        path = self._replies.path_of(agent_id)
        read = _read(self._replies.read(agent_id), kind)
        if isinstance(read, str):
            return Outcome(fingerprint, agent_id, Kind.UNREADABLE, reason=_cut(read), path=path)
        if read.verdict.fingerprint != fingerprint:
            reason = f"the reply is about {_cut(read.verdict.fingerprint)}"
            return Outcome(
                fingerprint, agent_id, Kind.OTHER_FINGERPRINT, read.verdict.decision, reason, path
            )
        return read


def _left_out(fingerprints: Sequence[str]) -> list[str]:
    """The note that muninn started no verifier again for these fingerprints, or no note. It is
    shown after `muninn: ` like the other notes of a reply."""
    if not fingerprints:
        return []
    return [
        f"did not start a verifier again for {plural(len(fingerprints), 'target')} whose "
        f"verifier the API declined in this audit: {_named(fingerprints)}"
    ]


def _failed(ran: _Ran, replies: Replies) -> Outcome:
    return Outcome(
        ran.target.fingerprint,
        ran.agent_id,
        Kind.DECLINED if ran.started.was_declined else Kind.FAILED,
        reason=_cut(ran.started.text.removeprefix("error: ")),
        path=replies.path_of(ran.agent_id),
    )


def _cut(text: str) -> str:
    return shown(text, MAX_REASON_CHARACTERS)
