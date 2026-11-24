import json
from collections.abc import Callable
from pathlib import Path

from muninn.core.audit import VERDICTS, AuditCheck, ScriptRun, fingerprint_problems
from muninn.flow.ports import SkillScripts

LEDGER_FILE = "coverage-ledger.json"
FINDINGS_FILE = "findings.json"
METADATA_FILE = "run-metadata.json"
FINAL_STATUSES = ("complete", "incomplete")


class _Unreadable:
    pass


_UNREADABLE = _Unreadable()


def check_audit_output(output_dir: Path, scripts: SkillScripts) -> AuditCheck:
    """Judge a finished audit output folder. Bad content becomes problems, never an exception."""
    problems: list[str] = []
    ledger = _validated(output_dir / LEDGER_FILE, scripts.validate_coverage_ledger, problems)
    findings = _validated(output_dir / FINDINGS_FILE, scripts.validate_findings, problems)
    units = _read_json(output_dir / LEDGER_FILE)
    records = _read_json(output_dir / FINDINGS_FILE)
    run_status, incomplete_reason = _run_state(output_dir / METADATA_FILE, problems)
    if units is not _UNREADABLE and records is not _UNREADABLE:
        problems += fingerprint_problems(records, units, complete=run_status == "complete")
    return AuditCheck(
        ledger=ledger,
        findings=findings,
        run_status=run_status,
        incomplete_reason=incomplete_reason,
        records=_count_verdicts(records),
        problems=problems,
    )


def _validated(
    path: Path, validate: Callable[[Path], ScriptRun], problems: list[str]
) -> ScriptRun | None:
    if not path.is_file():
        problems.append(f"{path.name} is missing from the output folder; write it there.")
        return None
    run = validate(path)
    if not run.passed:
        problems.append(
            f"The validator for {path.name} did not pass (exit code {run.exit_code}); "
            f"fix every error it reports:\n{run.output.strip()}"
        )
    return run


def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _UNREADABLE


def _run_state(path: Path, problems: list[str]) -> tuple[str | None, str | None]:
    if not path.is_file():
        problems.append(f"{path.name} is missing from the output folder; write it there.")
        return None, None
    metadata = _read_json(path)
    if not isinstance(metadata, dict):
        problems.append(f"{path.name} is not a readable JSON object.")
        return None, None
    status = metadata.get("run_status")
    reason = metadata.get("incomplete_reason")
    status = status if isinstance(status, str) else None
    reason = reason if isinstance(reason, str) and reason.strip() else None
    if status not in FINAL_STATUSES:
        found = "no run_status" if status is None else f"run_status {status!r}"
        problems.append(
            f"{path.name} has {found}; a finished run sets run_status to "
            "'complete' or 'incomplete'."
        )
    elif status == "incomplete" and reason is None:
        problems.append(f"{path.name} says the run is incomplete but gives no incomplete_reason.")
    return status, reason


def _count_verdicts(records: object) -> dict[str, int]:
    counts = dict.fromkeys(VERDICTS, 0)
    if isinstance(records, list):
        for record in records:
            verdict = record.get("verdict") if isinstance(record, dict) else None
            if isinstance(verdict, str) and verdict in counts:
                counts[verdict] += 1
    return counts
