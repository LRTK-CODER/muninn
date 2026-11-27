import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from devgates.merge_model import CheckResult, ChecksRecord, ReviewRecord
from devgates.paths import gates_home


class RecordError(Exception):
    pass


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def branch_key(branch: str) -> str:
    return branch.replace("/", "__")


def checks_path(commit: str) -> Path:
    return gates_home() / "checks" / f"{commit}.json"


def write_checks(record: ChecksRecord, output: str) -> Path:
    path = checks_path(record.commit)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.with_suffix(".log").write_text(output)
    path.write_text(json.dumps(asdict(record), indent=2) + "\n")
    return path


def read_checks(commit: str) -> ChecksRecord | None:
    path = checks_path(commit)
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text())
        results = tuple(CheckResult(**result) for result in raw["results"])
        return ChecksRecord(commit=raw["commit"], at=raw["at"], results=results)
    except (ValueError, KeyError, TypeError) as error:
        raise RecordError(f"{path} is not a record of the checks: {error!r}") from error


def reviews_directory(branch: str) -> Path:
    return gates_home() / "reviews" / branch_key(branch)


def read_reviews(branch: str) -> tuple[ReviewRecord, ...]:
    directory = reviews_directory(branch)
    if not directory.exists():
        return ()
    records = [_read_review(path) for path in directory.glob("*.json")]
    return tuple(sorted(records, key=lambda record: record.number))


def _read_review(path: Path) -> ReviewRecord:
    try:
        return ReviewRecord(**json.loads(path.read_text()))
    except (ValueError, TypeError) as error:
        raise RecordError(f"{path} is not a review record: {error!r}") from error


def next_review_number(branch: str) -> int:
    return max((record.number for record in read_reviews(branch)), default=0) + 1


def write_review(record: ReviewRecord, output: str) -> Path:
    directory = reviews_directory(record.branch)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{record.number}.txt").write_text(output)
    path = directory / f"{record.number}.json"
    path.write_text(json.dumps(asdict(record), indent=2) + "\n")
    return path


def made_since(
    records: tuple[ReviewRecord, ...], since: datetime | None
) -> tuple[ReviewRecord, ...]:
    """A branch name can be used again, and a review of the earlier pull request is not a review
    of this one."""
    if since is None:
        return records
    try:
        return tuple(record for record in records if datetime.fromisoformat(record.at) >= since)
    except ValueError as error:
        raise RecordError(f"a review record has a time that is not ISO 8601: {error}") from error
