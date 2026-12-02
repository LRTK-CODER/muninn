import copy
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from muninn.core.ledger import (
    EVIDENCE_FIELDS,
    REASSIGNABLE,
    SHOWN_ID_CHARACTERS,
    Candidate,
    Record,
    Unit,
    shown,
)

CHECK_TEXT_CHARACTERS = 4096
LEDGER_RESULT_CHARACTERS = 200
CUT_MARK = "…"
_EDGE_SPACE = "\ufeff"
CANDIDATE_DECISIONS = ("confirmed", "needs_validation", "rejected")
RECORD_DECISIONS = ("verified", "replace")
_NOT_A_HUNTER = "the reply does not read as a hunter's reply"
_RESULT_FIELDS = (
    ("reviewed_paths", "reviewed_paths"),
    ("checks", "local_checks"),
    ("candidate_fingerprints", "result_fingerprints"),
    ("unresolved", "unresolved"),
)


class ReplyKind(StrEnum):
    HUNTER = "hunter"
    CANDIDATE_VERIFIER = "candidate verifier"
    RECORD_VERIFIER = "record verifier"


def reply_kind(value: object) -> ReplyKind | None:
    """Who gave a parsed reply, by its shape: a hunter's reply has `units`, a candidate verifier's
    has a decision of the skill's three verdicts and a record, a record verifier's has the decision
    verified or replace."""
    if not isinstance(value, dict):
        return None
    if "units" in value:
        return ReplyKind.HUNTER
    decision = value.get("decision")
    if decision in RECORD_DECISIONS:
        return ReplyKind.RECORD_VERIFIER
    if decision in CANDIDATE_DECISIONS and "record" in value:
        return ReplyKind.CANDIDATE_VERIFIER
    return None


@dataclass(frozen=True, slots=True)
class HunterReply:
    """A hunter's reply read as the skill defines it: an entry for each unit, and the lists that
    muninn only reports back."""

    entries: tuple[Mapping[str, Any], ...]
    candidates: tuple[Mapping[str, Any], ...]
    hardening: tuple[Any, ...]
    uncovered: tuple[Any, ...]

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(entry["coverage_id"] for entry in self.entries)


def read_hunter(value: object) -> HunterReply:
    if not isinstance(value, dict):
        raise _not_a_hunter("it is not a JSON object")
    units = value.get("units")
    if not isinstance(units, list):
        raise _not_a_hunter("units is not a list")
    for index, entry in enumerate(units):
        if not isinstance(entry, dict) or not isinstance(entry.get("coverage_id"), str):
            raise _not_a_hunter(f"entry {index} of units is not an object with a coverage_id")
    lists: dict[str, tuple[Any, ...]] = {}
    for name in ("candidates", "hardening", "uncovered"):
        found = value.get(name, [])
        if not isinstance(found, list):
            raise _not_a_hunter(f"{name} is not a list")
        lists[name] = tuple(found)
    return HunterReply(tuple(units), lists["candidates"], lists["hardening"], lists["uncovered"])


def _not_a_hunter(why: str) -> ValueError:
    return ValueError(f"{_NOT_A_HUNTER}: {why}")


def hunter_refusal(reply: HunterReply, units: Sequence[Unit], agent_id: str) -> str | None:
    """Why the whole reply is refused: a unit named twice, a unit that is not in the ledger, or a
    unit that another sub-agent owns. None when no unit stops it."""
    twice = [coverage_id for coverage_id, count in Counter(reply.ids).items() if count > 1]
    if twice:
        return f"unit {_shown(twice[0])} is named twice in units; each unit may be named once"
    by_id = {unit["coverage_id"]: unit for unit in units}
    for coverage_id in reply.ids:
        if coverage_id not in by_id:
            return (
                f"unit {_shown(coverage_id)} is not in the ledger; "
                "use the coverage_id of a unit of the ledger"
            )
    for coverage_id in reply.ids:
        owner = by_id[coverage_id].get("agent_id")
        if isinstance(owner, str) and owner != agent_id:
            return f"unit {_shown(coverage_id)} is owned by {owner}, not by {agent_id}"
    return None


def assignment_problems(reply: HunterReply, assigned: Sequence[str]) -> list[str]:
    """How a reply differs from the units its hunter was given: each must appear once, and no
    other. The coverage IDs are written out in full, for the hunter to fix its reply."""
    problems = [
        f"{coverage_id} is named twice in units; give each assigned unit once"
        for coverage_id, count in Counter(reply.ids).items()
        if count > 1
    ]
    problems += [
        f"{coverage_id} is missing from units; give it an entry"
        for coverage_id in assigned
        if coverage_id not in reply.ids
    ]
    problems += [
        f"{coverage_id} is not assigned to you; leave it out of units"
        for coverage_id in dict.fromkeys(reply.ids)
        if coverage_id not in assigned
    ]
    return problems


def with_result(unit: Unit, entry: Mapping[str, Any], agent_id: str) -> Unit:
    """The unit with the hunter's result copied into it: the disposition as its status, the checks
    as its local_checks, the candidate fingerprints and the unresolved facts. A field the entry
    leaves out is left empty, and nothing is made up. What follows from the checks is derived from
    them: the unit's paths are the union of its checks' paths, a source check has `artifact: null`,
    and a check's result is cut to LEDGER_RESULT_CHARACTERS, since the hunter's whole reply is
    kept apart."""
    disposition = entry.get("disposition")
    if disposition not in REASSIGNABLE:
        raise ValueError(
            f"the disposition {_shown(str(disposition))} is not one of {', '.join(REASSIGNABLE)}"
        )
    for check in entry.get("checks") or []:
        if isinstance(check, dict) and check.get("method") == "local":
            raise ValueError(
                "a check with method local needs an artifact that muninn does not keep in this "
                "audit; give the check as method source with artifact null"
            )
    changed = copy.deepcopy(unit)
    changed["status"] = disposition
    changed["agent_id"] = agent_id
    for source, target in _RESULT_FIELDS:
        changed[target] = copy.deepcopy(entry.get(source, []))
    checks = changed["local_checks"]
    if isinstance(checks, list):
        for check in checks:
            if isinstance(check, dict):
                _condense_check(check)
        changed["reviewed_paths"] = _union_of_paths(checks)
    return changed


def _condense_check(check: dict[str, Any]) -> None:
    if check.get("method") == "source" and "artifact" not in check:
        check["artifact"] = None
    result = check.get("result")
    if isinstance(result, str) and _is_unicode_text(result):
        check["result"] = _excerpt(result)


def _is_unicode_text(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _excerpt(text: str) -> str:
    """The text when it fits in LEDGER_RESULT_CHARACTERS, else its start and a mark that says it
    was cut. The validator counts U+FEFF as whitespace at an edge, so the start drops it too. A
    start with nothing left is not marked: the text stays whole, for the validator to judge."""
    if _units(text) <= LEDGER_RESULT_CHARACTERS:
        return text.strip()
    start = _cut(text, LEDGER_RESULT_CHARACTERS - len(CUT_MARK)).strip(_EDGE_SPACE).strip()
    return start + CUT_MARK if start else text


def _union_of_paths(checks: Sequence[Any]) -> list[str]:
    return list(
        dict.fromkeys(
            path
            for check in checks
            if isinstance(check, dict) and isinstance(check.get("reviewed_paths"), list)
            for path in check["reviewed_paths"]
            if isinstance(path, str)
        )
    )


def planned_again(unit: Unit) -> Unit:
    """The unit planned with no owner and no evidence. Its archived attempts stay."""
    again = copy.deepcopy(unit)
    again["status"] = "planned"
    again["agent_id"] = None
    for name in EVIDENCE_FIELDS:
        again[name] = []
    return again


def remembered(reply: HunterReply, applied: Sequence[Unit], agent_id: str) -> dict[str, Candidate]:
    """The candidates of the reply whose fingerprint an applied unit lists, by fingerprint. A
    candidate that no unit lists cannot become a record, so it is not remembered."""
    listed = {
        fingerprint
        for unit in applied
        for fingerprint in unit.get("result_fingerprints", [])
        if isinstance(fingerprint, str)
    }
    found: dict[str, Candidate] = {}
    for candidate in reply.candidates:
        fingerprint = candidate.get("fingerprint") if isinstance(candidate, dict) else None
        if isinstance(fingerprint, str) and fingerprint in listed:
            found[fingerprint] = Candidate(
                title=str(candidate.get("title", "")),
                proposed_verdict=str(candidate.get("proposed_verdict", "?")),
                agent_id=agent_id,
            )
    return found


@dataclass(frozen=True, slots=True)
class Verdict:
    """A verifier's reply: its decision, the record it carries, and the fingerprint it is about."""

    decision: str
    record: Record | None
    fingerprint: str


def read_verdict(value: object) -> Verdict:
    kind = reply_kind(value)
    if kind is None or kind is ReplyKind.HUNTER or not isinstance(value, dict):
        raise ValueError(
            "the reply does not read as a verifier's reply: a verifier gives a decision and "
            "a record"
        )
    decision = str(value["decision"])
    if kind is ReplyKind.RECORD_VERIFIER and decision == "verified":
        fingerprint = value.get("fingerprint")
        if not isinstance(fingerprint, str) or not fingerprint:
            raise ValueError("the reply verifies a record but has no fingerprint of it")
        return Verdict(decision, None, fingerprint)
    record = value.get("record")
    fingerprint = record.get("fingerprint") if isinstance(record, dict) else None
    if not isinstance(fingerprint, str) or not fingerprint:
        raise ValueError("the reply has no record that is an object with a fingerprint")
    return Verdict(decision, copy.deepcopy(record), fingerprint)


def verdict_record(verdict: Verdict) -> Record:
    """The candidate verifier's record, with its verdict set to the decision."""
    if verdict.record is None:
        raise ValueError("the reply has no record")
    return {**copy.deepcopy(verdict.record), "verdict": verdict.decision}


def with_source_check(unit: Unit, verifier: str, record: Record) -> Unit:
    """The unit with a source check owned by the verifier, which records the decision on it: the
    files of the record's trace and evidence, the record's title as the invariant, and the verdict
    and the description as the result, cut to the limit of the validator. A check of the same
    verifier is replaced. The unit's own paths stay the union of the paths of its checks."""
    title, description = record.get("title"), record.get("description")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("the record has no title")
    if not isinstance(description, str) or not description.strip():
        raise ValueError("the record has no description")
    paths = _files_of(record)
    if not paths:
        raise ValueError("the trace and the evidence of the record name no file")
    check = {
        "agent_id": verifier,
        "reviewed_paths": paths,
        "invariant": _cut(title),
        "method": "source",
        "result": _cut(f"{record.get('verdict')}: {description}"),
        "artifact": None,
    }
    checks = [
        old
        for old in unit.get("local_checks") or []
        if not (isinstance(old, dict) and old.get("agent_id") == verifier)
    ]
    checks.append(check)
    changed = copy.deepcopy(unit)
    changed["local_checks"] = checks
    changed["reviewed_paths"] = list(
        dict.fromkeys(
            path
            for old in checks
            if isinstance(old, dict)
            for path in old.get("reviewed_paths") or []
            if isinstance(path, str)
        )
    )
    return changed


def _files_of(record: Record) -> list[str]:
    points = [
        point
        for name in ("trace", "evidence")
        if isinstance(listed := record.get(name), list)
        for point in listed
    ]
    return list(
        dict.fromkeys(
            point["file"]
            for point in points
            if isinstance(point, dict) and isinstance(point.get("file"), str)
        )
    )


def _units(text: str) -> int:
    return sum(2 if ord(character) > 0xFFFF else 1 for character in text)


def _cut(text: str, limit: int = CHECK_TEXT_CHARACTERS) -> str:
    """The text cut to `limit` UTF-16 code units, the unit the validator counts in, without
    splitting a character."""
    kept: list[str] = []
    used = 0
    for character in text:
        used += 2 if ord(character) > 0xFFFF else 1
        if used > limit:
            break
        kept.append(character)
    return "".join(kept).strip()


def _shown(text: str) -> str:
    return repr(shown(text, SHOWN_ID_CHARACTERS))
