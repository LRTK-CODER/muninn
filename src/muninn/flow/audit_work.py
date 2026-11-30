from collections.abc import Collection, Sequence
from dataclasses import replace

from muninn.core.audit import (
    ARCHITECTURE_FILE,
    MISSING_UNITS,
    REPORT_FILE,
    OpenUnit,
    OpenWork,
)
from muninn.core.results import plural
from muninn.flow.audit_check import FINDINGS_FILE, LEDGER_FILE
from muninn.flow.audit_tools import OUTPUT

MAX_WORK_ROUNDS = 10
MAX_IDLE_WORK_ROUNDS = 2
OPEN_WORK_REASON = "open_work_not_closed"
MAX_LISTED = 20
MAX_SHOWN_CHARACTERS = 300

RECONNAISSANCE = f"Do the skill's reconnaissance and write {OUTPUT}/{ARCHITECTURE_FILE}."
SEEDING = (
    f"Seed {OUTPUT}/{LEDGER_FILE} with the coverage units of the reconnaissance, as the skill says."
)
HUNTING = (
    "Start a hunter sub-agent for each planned unit, or for closely related units, with "
    "spawn_subagent and an agent_id, and record each hunter's result in the ledger."
)
HUNTING_BY_MUNINN = (
    "Call hunt_units with the hunter's prompt. It starts one hunter for each planned unit and "
    "applies the reply of each. Defer a planned unit that needs no hunter in a reply before that "
    "call, and deal with each part of its summary that reports a hunter that failed."
)
RECORDING = (
    "Record the result of each in_progress unit's agent in the ledger. Where that agent gave no "
    "usable result, set the unit back to planned as the skill says and give it to a new hunter "
    "with a new agent_id."
)
RECORDING_BY_MUNINN = (
    "Record the result of each in_progress unit's agent in the ledger. Where that agent gave no "
    "usable result, set the unit back to planned as the skill says and call hunt_units to start "
    "a hunter for it again."
)
VALIDATING = (
    "Validate each fingerprint with no record as the skill's Phase 3 says: give the candidate to "
    "a fresh "
    f"verifier sub-agent, then write its final record to {OUTPUT}/{FINDINGS_FILE} as "
    "needs_validation or rejected. No target code runs here, so no record is confirmed."
)
VALIDATING_KEPT = (
    "Validate the fingerprints listed above as the skill's Phase 3 says: call verify_candidates "
    "with the verifier's prompt and no fingerprints. It gives each of them to a fresh verifier "
    "and saves the record of each reply it can apply. Deal with each line of its summary that "
    "says a reply was not applied. No target code runs here, so no record is confirmed."
)
REPORTS = (
    f"Bring REPORT.md, FINDINGS-DETAIL.md and NEEDS-VALIDATION.md in {OUTPUT} in line with "
    "the final records and ledger, as the skill's Phase 6 says."
)
UNITS_REST = f"every unit in {OUTPUT}/{LEDGER_FILE} whose status is planned or in_progress"
FINGERPRINTS_REST = (
    f"every fingerprint in a unit's result_fingerprints with no record in {OUTPUT}/{FINDINGS_FILE}"
)
FINISHING = "Finish again. muninn reads the output folder again after you stop."


def without_fingerprints(work: OpenWork, left_out: Collection[str]) -> OpenWork:
    """The open work with the fingerprints in `left_out` taken out of its list of fingerprints with
    no record."""
    return replace(
        work,
        fingerprints=tuple(
            found for found in work.fingerprints if found.fingerprint not in left_out
        ),
    )


def work_message(
    work: OpenWork,
    round_number: int,
    *,
    muninn_keeps_ledger: bool = False,
    muninn_starts_hunters: bool = False,
) -> str:
    """The next task for a main agent that stopped with work still open. It has a step for each
    kind of work that is listed. When muninn keeps the ledger, the step for a fingerprint with no
    record names verify_candidates, and when muninn starts the hunters, the steps for a planned
    unit and for an in_progress unit name hunt_units."""
    steps = []
    if ARCHITECTURE_FILE in work.missing:
        steps.append(RECONNAISSANCE)
    if MISSING_UNITS in work.missing:
        steps.append(SEEDING)
    if any(unit.status == "planned" for unit in work.units):
        steps.append(HUNTING_BY_MUNINN if muninn_starts_hunters else HUNTING)
    if any(unit.status == "in_progress" for unit in work.units):
        steps.append(RECORDING_BY_MUNINN if muninn_starts_hunters else RECORDING)
    if work.fingerprints:
        steps.append(VALIDATING_KEPT if muninn_keeps_ledger else VALIDATING)
    if (
        work.units
        or work.fingerprints
        or MISSING_UNITS in work.missing
        or REPORT_FILE in work.missing
        or work.stale_report
    ):
        steps.append(REPORTS)
    steps.append(FINISHING)
    return (
        "muninn read the output folder after you stopped, and the audit is not finished. This "
        f"work is still open:\n\n{_listing(work)}\n\nDo this:\n{_bullets(steps)}\n\n"
        f"This is work round {round_number}."
    )


def last_work_message(work: OpenWork, rounds: int) -> str:
    """The message for an audit that says complete when muninn gives up on its open work."""
    return (
        "muninn read the output folder after you stopped, and after "
        f"{plural(rounds, 'work round')} this work is still open:\n\n{_listing(work)}\n\n"
        f"Set run_status in {OUTPUT}/run-metadata.json to incomplete with the incomplete_reason "
        f"{OPEN_WORK_REASON}, name the work that is still open at the top of the report, then "
        "finish. muninn checks the output folder again after you stop."
    )


def open_work_text(work: OpenWork) -> str:
    """The open work as counts, such as `6 units with no result and 10 fingerprints with no
    record`."""
    parts = []
    if ARCHITECTURE_FILE in work.missing:
        parts.append(f"no {ARCHITECTURE_FILE}")
    if MISSING_UNITS in work.missing:
        parts.append("no coverage unit")
    if work.units:
        parts.append(f"{plural(len(work.units), 'unit')} with no result")
    if work.fingerprints:
        parts.append(f"{plural(len(work.fingerprints), 'fingerprint')} with no record")
    if REPORT_FILE in work.missing:
        parts.append(f"no {REPORT_FILE}")
    if work.stale_report:
        parts.append(f"a {REPORT_FILE} older than the records")
    if len(parts) < 2:
        return "".join(parts) or "nothing"
    return f"{', '.join(parts[:-1])} and {parts[-1]}"


def not_closed_problem(work: OpenWork, rounds: int) -> str:
    return (
        f"after {plural(rounds, 'work round')} the output folder still showed "
        f"{open_work_text(work)}, and the run did not end as incomplete with the reason "
        f"{OPEN_WORK_REASON}."
    )


def _listing(work: OpenWork) -> str:
    blocks = []
    lacking = []
    if ARCHITECTURE_FILE in work.missing:
        lacking.append(f"{OUTPUT}/{ARCHITECTURE_FILE} is missing.")
    if MISSING_UNITS in work.missing:
        lacking.append(f"{OUTPUT}/{LEDGER_FILE} holds no coverage unit.")
    if REPORT_FILE in work.missing:
        lacking.append(f"{OUTPUT}/{REPORT_FILE} is missing.")
    if work.stale_report:
        lacking.append(
            f"{OUTPUT}/{REPORT_FILE} was written before the records or the state of a unit "
            "last changed."
        )
    if lacking:
        blocks.append(_bullets(lacking))
    if work.units:
        lines = [_unit_line(unit) for unit in work.units[:MAX_LISTED]]
        title = f"Units with no result ({len(work.units)})"
        blocks.append(_list(title, lines, len(work.units), UNITS_REST))
    if work.fingerprints:
        lines = [
            f"{_shown(found.fingerprint)} (unit {_shown(found.unit)})"
            for found in work.fingerprints[:MAX_LISTED]
        ]
        title = (
            f"Fingerprints with no record in {OUTPUT}/{FINDINGS_FILE} ({len(work.fingerprints)})"
        )
        blocks.append(_list(title, lines, len(work.fingerprints), FINGERPRINTS_REST))
    return "\n\n".join(blocks)


def _unit_line(unit: OpenUnit) -> str:
    agent = "" if unit.agent_id is None else f", agent {_shown(unit.agent_id)}"
    return f"{_shown(unit.name)}: {unit.status}{agent}"


def _list(title: str, shown: Sequence[str], total: int, rest: str) -> str:
    """A titled list of the entries already cut to MAX_LISTED. When `total` is more, the last line
    says that the rest of the work is still the agent's."""
    lines = list(shown)
    if total > len(lines):
        lines.append(f"and {total - len(lines)} more: {rest}")
    return f"{title}:\n{_bullets(lines)}"


def _bullets(lines: Sequence[str]) -> str:
    return "\n".join(f"- {line}" for line in lines)


def _shown(text: str) -> str:
    if len(text) <= MAX_SHOWN_CHARACTERS:
        return text
    return f"{text[:MAX_SHOWN_CHARACTERS]}..."
