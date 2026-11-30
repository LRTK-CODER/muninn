import json
import stat
from collections.abc import Callable, Collection
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from muninn.core.audit import (
    ARCHITECTURE_FILE,
    REPORT_FILE,
    VERDICTS,
    AuditCheck,
    OpenWork,
    ScriptRun,
    agent_id_problems,
    confirmed_problems,
    fingerprint_problems,
    open_work,
    record_digest,
    unfinished_unit_problems,
)
from muninn.core.ledger import Record, Unit
from muninn.flow.ports import SkillScripts

LEDGER_FILE = "coverage-ledger.json"
FINDINGS_FILE = "findings.json"
METADATA_FILE = "run-metadata.json"
FINAL_STATUSES = ("complete", "incomplete")
MAX_READ_BYTES = 5 * 1024 * 1024


class _Kind(Enum):
    MISSING = "missing"
    REGULAR = "regular"
    OTHER = "other"


class _Unreadable:
    pass


_UNREADABLE = _Unreadable()


def check_audit_output(
    output_dir: Path,
    scripts: SkillScripts,
    started_agent_ids: Collection[str] | None = None,
    *,
    open_work_is_not_a_problem: bool = False,
) -> AuditCheck:
    """Judge a finished audit output folder. Bad content becomes problems, never an exception.

    With `started_agent_ids`, every agent a ledger unit or one of its archived attempts names must
    be one of them. With None the folder is judged without a run behind it, and that rule is off.

    A complete run must have a ledger with a unit, no unit that is planned or in progress, and a
    record for every fingerprint a unit lists. With `open_work_is_not_a_problem` the check leaves
    those rules to the caller, which reads the work with `read_open_work`: whatever the run
    status, an absent coverage-ledger.json is no problem, and a unit that is not finished or a
    fingerprint with no record is none either. A ledger that is there must still pass its
    validator and be readable, and a record that no unit lists is still a problem. The rules for
    findings.json and run-metadata.json do not change.
    """
    problems: list[str] = []
    run_status, incomplete_reason = _run_state(output_dir / METADATA_FILE, problems)
    may_be_absent = run_status == "incomplete" and incomplete_reason is not None
    ledger = _validated(
        output_dir / LEDGER_FILE,
        scripts.validate_coverage_ledger,
        problems,
        may_be_absent=may_be_absent or open_work_is_not_a_problem,
    )
    findings = _validated(
        output_dir / FINDINGS_FILE, scripts.validate_findings, problems, may_be_absent=may_be_absent
    )
    units = _read_json(output_dir / LEDGER_FILE)
    records = _read_json(output_dir / FINDINGS_FILE)
    problems += _unreadable_problems(LEDGER_FILE, ledger, units)
    problems += _unreadable_problems(FINDINGS_FILE, findings, records)
    if records is not _UNREADABLE:
        problems += confirmed_problems(records)
    closed_work_required = run_status == "complete" and not open_work_is_not_a_problem
    if units is not _UNREADABLE and records is not _UNREADABLE:
        problems += fingerprint_problems(records, units, complete=closed_work_required)
    if units is not _UNREADABLE and started_agent_ids is not None:
        problems += agent_id_problems(units, started_agent_ids)
    if units is not _UNREADABLE and closed_work_required:
        problems += unfinished_unit_problems(units)
    return AuditCheck(
        ledger=ledger,
        findings=findings,
        run_status=run_status,
        incomplete_reason=incomplete_reason,
        records=_count_verdicts(records),
        problems=[_encodable(problem) for problem in problems],
    )


@dataclass(frozen=True, slots=True)
class OutputState:
    """What the stop gate compares between two stops: the digest of the records and the units
    (`record_digest`) and the stamp of the report, or None when REPORT.md is not a regular file.
    The stamp is the file's inode number, its modification time in nanoseconds and its size. A
    write replaces the file, so the inode tells two writes apart that fall in one tick of a coarse
    clock."""

    records: str
    report: tuple[int, int, int] | None


def read_output_state(output_dir: Path) -> OutputState:
    """The state of the output folder that decides whether the report is older than the records,
    read from its files with no model call. A file that is absent, not a regular file or not
    readable as JSON counts as empty."""
    return OutputState(
        records=record_digest(
            _read_json(output_dir / LEDGER_FILE), _read_json(output_dir / FINDINGS_FILE)
        ),
        report=_stamp(output_dir / REPORT_FILE),
    )


def read_open_work(output_dir: Path, *, stale_report: bool = False) -> OpenWork:
    """The unfinished work the output folder shows, read from its files with no model call. A file
    that is absent, not a regular file or not readable as JSON counts as empty. `stale_report` is
    the gate's own finding that REPORT.md is older than the records: the folder alone cannot say
    it. It counts only while REPORT.md is a regular file."""
    return open_work(
        _read_json(output_dir / LEDGER_FILE),
        _read_json(output_dir / FINDINGS_FILE),
        architecture=_kind(output_dir / ARCHITECTURE_FILE) is _Kind.REGULAR,
        report=_kind(output_dir / REPORT_FILE) is _Kind.REGULAR,
        stale_report=stale_report,
    )


def read_units_and_records(output_dir: Path) -> tuple[list[Unit], list[Record]]:
    """The units of the coverage ledger and the records of findings.json, each as a list of
    objects. A file that is absent, not a regular file or not readable as a JSON list counts as
    empty, and an entry that is not an object is left out."""
    return _objects(_read_json(output_dir / LEDGER_FILE)), _objects(
        _read_json(output_dir / FINDINGS_FILE)
    )


def _objects(parsed: object) -> list[dict[str, Any]]:
    if not isinstance(parsed, list):
        return []
    return [entry for entry in parsed if isinstance(entry, dict)]


def _stamp(path: Path) -> tuple[int, int, int] | None:
    try:
        info = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    return info.st_ino, info.st_mtime_ns, info.st_size


def _unreadable_problems(name: str, validated: ScriptRun | None, parsed: object) -> list[str]:
    if validated is None or not validated.passed or parsed is not _UNREADABLE:
        return []
    return [
        f"muninn could not read {name} as JSON within its limits, so it cannot check it against "
        f"the other files. Rewrite it as plain UTF-8 JSON of at most {MAX_READ_BYTES} bytes, with "
        "each property appearing once in an object and numbers of ordinary size."
    ]


def _encodable(text: str) -> str:
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def _validated(
    path: Path,
    validate: Callable[[Path], ScriptRun],
    problems: list[str],
    *,
    may_be_absent: bool,
) -> ScriptRun | None:
    if may_be_absent and _kind(path) is _Kind.MISSING:
        return None
    if not _present(path, problems):
        return None
    run = validate(path)
    if not run.passed:
        problems.append(
            f"The validator for {path.name} did not pass (exit code {run.exit_code}); "
            f"fix every error it reports:\n{run.output.strip()}"
        )
    return run


def _kind(path: Path) -> _Kind:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return _Kind.MISSING
    except OSError:
        return _Kind.OTHER
    return _Kind.REGULAR if stat.S_ISREG(mode) else _Kind.OTHER


def file_problem(path: Path) -> str | None:
    """Why the output file cannot be judged, or None when it is a regular file."""
    match _kind(path):
        case _Kind.MISSING:
            return f"{path.name} is missing from the output folder; write it there."
        case _Kind.OTHER:
            return (
                f"{path.name} in the output folder is not a regular file; write it as a plain file."
            )
        case _Kind.REGULAR:
            return None


def _present(path: Path, problems: list[str]) -> bool:
    problem = file_problem(path)
    if problem is not None:
        problems.append(problem)
    return problem is None


def _read_json(path: Path) -> object:
    if _kind(path) is not _Kind.REGULAR:
        return _UNREADABLE
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_READ_BYTES + 1)
        if len(data) > MAX_READ_BYTES:
            return _UNREADABLE
        return json.loads(data.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return _UNREADABLE


def read_run_state(output_dir: Path) -> tuple[str | None, str | None]:
    """The run_status and the incomplete_reason run-metadata.json holds, read with no model call.
    The status is None when the file is missing, is not a readable JSON object or has no
    run_status, and the reason is None when it is absent or blank."""
    return _run_state(output_dir / METADATA_FILE, [])


def _run_state(path: Path, problems: list[str]) -> tuple[str | None, str | None]:
    if not _present(path, problems):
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
