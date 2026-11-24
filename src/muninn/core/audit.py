from typing import Self

from pydantic import BaseModel, ConfigDict, Field

OUTPUT_CAP_BYTES = 64 * 1024
VERDICTS = ("confirmed", "needs_validation", "rejected")


class ScriptRun(BaseModel):
    """What one of the skill's scripts did: its exit code and its stdout followed by its stderr."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    exit_code: int
    output: str = Field(max_length=OUTPUT_CAP_BYTES)

    @property
    def passed(self) -> bool:
        return self.exit_code == 0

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
    return problems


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
