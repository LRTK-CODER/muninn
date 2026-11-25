import re
from collections.abc import Collection
from typing import Self

from pydantic import BaseModel, ConfigDict, Field

OUTPUT_CAP_BYTES = 64 * 1024
VERDICTS = ("confirmed", "needs_validation", "rejected")
MAX_PROBLEMS = 20
UNFINISHED_STATUSES = ("planned", "in_progress")
NOT_RUN = -1
AGENT_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
RESERVED_AGENT_ID = re.compile(r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])$")
MAX_SHOWN_ID_CHARACTERS = 80
MAX_SHOWN_AGENT_IDS = 5


class ScriptRun(BaseModel):
    """What one of the skill's scripts did: its exit code and its stdout followed by its stderr."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    exit_code: int
    output: str = Field(max_length=OUTPUT_CAP_BYTES)

    @property
    def passed(self) -> bool:
        return self.exit_code == 0

    @property
    def did_not_run(self) -> bool:
        """The script never ran to an exit: its output is the reason, and the agent can't fix it."""
        return self.exit_code < 0

    @classmethod
    def capture(cls, exit_code: int, stdout: bytes, stderr: bytes) -> Self:
        text = (stdout + stderr)[:OUTPUT_CAP_BYTES].decode("utf-8", errors="replace")
        return cls(exit_code=exit_code, output=text)


class AuditCheck(BaseModel):
    """The verdict on a finished audit output folder. No problems means muninn accepts it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger: ScriptRun | None
    findings: ScriptRun | None
    run_status: str | None
    incomplete_reason: str | None
    records: dict[str, int]
    problems: list[str]


def fingerprint_problems(records: object, ledger_units: object, *, complete: bool) -> list[str]:
    """Where the fingerprints of findings.json and of the coverage ledger disagree.

    Every record needs a ledger unit that lists its fingerprint, in its live state or in one of its
    archived attempts. A complete run also needs a record for every fingerprint a live unit lists.
    An incomplete run keeps unvalidated candidates in the ledger only, so that direction is not
    checked for it. Malformed shapes are skipped: the validators report them.
    """
    recorded = _recorded_fingerprints(records)
    listed = _listed_fingerprints(ledger_units)
    archived = _archived_fingerprints(ledger_units)
    problems = [
        f"findings.json has a record with fingerprint {fingerprint}, but no coverage ledger unit "
        "lists it in result_fingerprints; list it in the unit that produced it."
        for fingerprint in recorded
        if fingerprint not in listed and fingerprint not in archived
    ]
    if complete:
        problems += [
            f"Coverage ledger unit {listed[fingerprint]} lists fingerprint {fingerprint} in "
            "result_fingerprints, but findings.json has no record with it; add the record, or "
            "set run_status to incomplete with an incomplete_reason if it could not be validated."
            for fingerprint in listed
            if fingerprint not in recorded
        ]
    return _capped(problems)


def confirmed_problems(records: object) -> list[str]:
    """One problem for each record with the verdict confirmed.

    muninn runs no target code and the agents have no shell, so no record can hold an observed
    result. The skill gives such a record the verdict needs_validation. Malformed shapes are
    skipped: the validators report them.
    """
    if not isinstance(records, list):
        return []
    problems: list[str] = []
    for index, record in enumerate(records):
        if not isinstance(record, dict) or record.get("verdict") != "confirmed":
            continue
        fingerprint = record.get("fingerprint")
        name = (
            f"with fingerprint {fingerprint}"
            if isinstance(fingerprint, str)
            else f"at position {index}"
        )
        problems.append(
            f"findings.json has a confirmed record {name}, but muninn ran no target code and the "
            "agents have no shell, so no record can hold an observed result. Rewrite it as a "
            "needs_validation record: use claimed_root_cause, blockers and a validation_plan, "
            "name the missing execution as the blocker, and remove root_cause, "
            "intended_behavior, conditions, execution, remediation, severity and confidence."
        )
    return _capped(problems)


def unfinished_unit_problems(ledger_units: object) -> list[str]:
    """What stops a ledger from belonging to a complete run: no units, or units still unfinished.

    The ledger validator does not know the run status, so it accepts both. Malformed shapes give
    nothing: the validator reports them.
    """
    if not isinstance(ledger_units, list):
        return []
    if not ledger_units:
        return [
            "The coverage ledger has no units, but run_status is complete; a complete run needs "
            "at least one coverage unit. If no audit pass ran, set run_status to incomplete with "
            "an incomplete_reason."
        ]
    problems: list[str] = []
    for index, unit in enumerate(ledger_units):
        status = unit.get("status") if isinstance(unit, dict) else None
        if status not in UNFINISHED_STATUSES:
            continue
        coverage_id = unit.get("coverage_id")
        name = coverage_id if isinstance(coverage_id, str) else f"at position {index}"
        problems.append(
            f"Coverage ledger unit {name} has status {status}, but run_status is complete; mark "
            "it deferred with its reason, or set run_status to incomplete with an "
            "incomplete_reason."
        )
    return _capped(problems)


def is_agent_id(value: object) -> bool:
    """Whether the audit skill's validators accept the value as an agent ID."""
    return (
        isinstance(value, str)
        and AGENT_ID_PATTERN.fullmatch(value) is not None
        and RESERVED_AGENT_ID.fullmatch(value) is None
    )


def agent_id_problems(ledger_units: object, started: Collection[str]) -> list[str]:
    """One problem for each ledger unit whose agent, or the agent of one of its archived attempts,
    is not an agent ID that muninn started in this run.

    A unit with no agent is not a problem. Malformed shapes are skipped: the validators report
    them.
    """
    if not isinstance(ledger_units, list):
        return []
    problems: list[str] = []
    for index, unit in enumerate(ledger_units):
        if not isinstance(unit, dict):
            continue
        named = _named_agent_ids(unit)
        missing = [agent_id for agent_id in named if agent_id not in started]
        if not missing:
            continue
        coverage_id = unit.get("coverage_id")
        name = coverage_id if isinstance(coverage_id, str) else f"at position {index}"
        shown = missing[:MAX_SHOWN_AGENT_IDS]
        names = " and ".join(f"agent_id {agent_id[:MAX_SHOWN_ID_CHARACTERS]}" for agent_id in shown)
        if len(missing) > len(shown):
            names += f" and {len(missing) - len(shown)} more"
        one = len(missing) == 1
        problems.append(
            f"Coverage ledger unit {name} names {names}, but no sub-agent was started with "
            f"{'that agent_id' if one else 'those agent_ids'} in this run; start "
            f"{'it' if one else 'each'} with spawn_subagent and pass agent_id, or correct the "
            "ledger."
        )
    return _capped(problems)


def _named_agent_ids(unit: dict[object, object]) -> list[str]:
    attempts = unit.get("attempts")
    entries = [unit, *(attempts if isinstance(attempts, list) else [])]
    named = (entry.get("agent_id") for entry in entries if isinstance(entry, dict))
    return list(dict.fromkeys(agent_id for agent_id in named if isinstance(agent_id, str)))


def _capped(problems: list[str]) -> list[str]:
    if len(problems) <= MAX_PROBLEMS:
        return problems
    left_out = len(problems) - MAX_PROBLEMS
    return [
        *problems[:MAX_PROBLEMS],
        f"{left_out} more problems of this kind are not listed; fix these and check again.",
    ]


def _recorded_fingerprints(records: object) -> list[str]:
    found: list[str] = []
    if isinstance(records, list):
        for record in records:
            fingerprint = record.get("fingerprint") if isinstance(record, dict) else None
            if isinstance(fingerprint, str) and fingerprint not in found:
                found.append(fingerprint)
    return found


def _listed_fingerprints(ledger_units: object) -> dict[str, str]:
    found: dict[str, str] = {}
    if not isinstance(ledger_units, list):
        return found
    for index, unit in enumerate(ledger_units):
        if not isinstance(unit, dict) or not isinstance(unit.get("result_fingerprints"), list):
            continue
        coverage_id = unit.get("coverage_id")
        name = coverage_id if isinstance(coverage_id, str) else f"at position {index}"
        for fingerprint in unit["result_fingerprints"]:
            if isinstance(fingerprint, str):
                found.setdefault(fingerprint, name)
    return found


def _archived_fingerprints(ledger_units: object) -> set[str]:
    found: set[str] = set()
    if not isinstance(ledger_units, list):
        return found
    for unit in ledger_units:
        attempts = unit.get("attempts") if isinstance(unit, dict) else None
        for attempt in attempts if isinstance(attempts, list) else []:
            fingerprints = attempt.get("result_fingerprints") if isinstance(attempt, dict) else None
            if isinstance(fingerprints, list):
                found.update(entry for entry in fingerprints if isinstance(entry, str))
    return found
