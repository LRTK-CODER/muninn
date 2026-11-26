from collections.abc import Sequence

from muninn.core.audit import ARCHITECTURE_FILE, MISSING_UNITS, OpenWork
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
RECORDING = (
    "Record the result of each in_progress unit's agent in the ledger. Where that agent gave no "
    "usable result, set the unit back to planned as the skill says and give it to a new hunter "
    "with a new agent_id."
)
VALIDATING = (
    "Validate each listed fingerprint as the skill's Phase 3 says: give the candidate to a fresh "
    f"verifier sub-agent, then write its final record to {OUTPUT}/{FINDINGS_FILE} as "
    "needs_validation or rejected. No target code runs here, so no record is confirmed."
)
FINISHING = "Finish again. muninn reads the output folder again after you stop."


def work_message(work: OpenWork, round_number: int) -> str:
    """The next task for a main agent that stopped with work still open. It has a step for each
    kind of work that is listed."""
    steps = []
    if ARCHITECTURE_FILE in work.missing:
        steps.append(RECONNAISSANCE)
    if MISSING_UNITS in work.missing:
        steps.append(SEEDING)
    if any(unit.status == "planned" for unit in work.units):
        steps.append(HUNTING)
    if any(unit.status == "in_progress" for unit in work.units):
        steps.append(RECORDING)
    if work.fingerprints:
        steps.append(VALIDATING)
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
        f"{OPEN_WORK_REASON}, name the open units and fingerprints at the top of the report, then "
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
    if lacking:
        blocks.append(_bullets(lacking))
    if work.units:
        lines = [
            f"{_shown(unit.name)}: {unit.status}"
            + ("" if unit.agent_id is None else f", agent {_shown(unit.agent_id)}")
            for unit in work.units
        ]
        blocks.append(_list(f"Units with no result ({len(lines)})", lines))
    if work.fingerprints:
        lines = [
            f"{_shown(found.fingerprint)} (unit {_shown(found.unit)})"
            for found in work.fingerprints
        ]
        title = f"Fingerprints with no record in {OUTPUT}/{FINDINGS_FILE} ({len(lines)})"
        blocks.append(_list(title, lines))
    return "\n\n".join(blocks)


def _list(title: str, lines: Sequence[str]) -> str:
    shown = list(lines[:MAX_LISTED])
    if len(lines) > MAX_LISTED:
        shown.append(f"and {len(lines) - MAX_LISTED} more")
    return f"{title}:\n{_bullets(shown)}"


def _bullets(lines: Sequence[str]) -> str:
    return "\n".join(f"- {line}" for line in lines)


def _shown(text: str) -> str:
    if len(text) <= MAX_SHOWN_CHARACTERS:
        return text
    return f"{text[:MAX_SHOWN_CHARACTERS]}..."
