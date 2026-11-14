"""Copy OML answer files into muninn's benchmark data, once, then delete this script.

    uv run python -m benchmarks.scoring.import_oml <OML answers folder> <benchmarks folder> \
        [--set dev] [--cases vampi ...]

Run it as a person or a non-development agent. It validates every chosen file, copies the bytes
unchanged to <benchmarks folder>/<set>/answers/<case>.json, checks each copy's sha256 against the
source, and records the OML commit, the hashes, and counts in <set>/PROVENANCE.json. It prints
counts only, never an endpoint.
"""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from benchmarks.scoring.answers import ANSWER_SETS, AnswerFormatError, answers_dir, parse_answers

DEFAULT_CASES = ("vampi",)
PROVENANCE = "PROVENANCE.json"


class ImportFailedError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class ImportedFile:
    case: str
    sha256: str
    endpoints: int
    statuses: dict[str, int]
    snapshot_kind: str


def import_cases(
    source_dir: Path, data_root: Path, answer_set: str, cases: Sequence[str]
) -> list[ImportedFile]:
    if answer_set not in ANSWER_SETS:
        raise ImportFailedError(f"unknown set {answer_set!r}")
    source_dir = source_dir.resolve()
    sources = {case: source_dir / f"{case}.json" for case in cases}
    for case, path in sources.items():
        if not path.is_file():
            raise ImportFailedError(f"{case}: no such answer file in the source folder")
    commit = _committed_commit(source_dir, list(sources.values()))
    contents = {case: path.read_bytes() for case, path in sources.items()}
    summaries = {case: _summarize(case, content) for case, content in contents.items()}
    destination = answers_dir(data_root, answer_set)
    for case, content in contents.items():
        existing = destination / f"{case}.json"
        if existing.exists() and existing.read_bytes() != content:
            raise ImportFailedError(f"{case}: a different file is already imported")
    destination.mkdir(parents=True, exist_ok=True)
    for case, summary in summaries.items():
        copy = destination / f"{case}.json"
        copy.write_bytes(contents[case])
        if hashlib.sha256(copy.read_bytes()).hexdigest() != summary.sha256:
            raise ImportFailedError(f"{case}: the copy differs from the source")
    _write_provenance(data_root / answer_set / PROVENANCE, commit, list(summaries.values()))
    return list(summaries.values())


def _summarize(case: str, content: bytes) -> ImportedFile:
    try:
        answers = parse_answers(content.decode("utf-8"))
    except (AnswerFormatError, UnicodeDecodeError) as error:
        raise ImportFailedError(f"{case}: does not follow answer format 1: {error}") from error
    statuses = Counter(endpoint.status.value for endpoint in answers.endpoints)
    return ImportedFile(
        case=case,
        sha256=hashlib.sha256(content).hexdigest(),
        endpoints=len(answers.endpoints),
        statuses=dict(sorted(statuses.items())),
        snapshot_kind=answers.snapshot.kind,
    )


def _committed_commit(source_dir: Path, files: list[Path]) -> str:
    try:
        commit = _git(source_dir, "rev-parse", "HEAD")
        dirty = _git(source_dir, "status", "--porcelain", "--", *(str(f) for f in files))
    except (subprocess.CalledProcessError, FileNotFoundError) as error:
        raise ImportFailedError("the source folder is not inside a git repository") from error
    if dirty:
        raise ImportFailedError("a chosen file has uncommitted changes, so no commit describes it")
    return commit


def _git(directory: Path, *arguments: str) -> str:
    git = shutil.which("git")
    if git is None:
        raise FileNotFoundError("git")
    done = subprocess.run(  # noqa: S603
        [git, "-C", str(directory), *arguments], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def _write_provenance(path: Path, commit: str, files: list[ImportedFile]) -> None:
    recorded = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"files": {}}
    for item in files:
        recorded["files"][f"{item.case}.json"] = {
            "oml_commit": commit,
            "sha256": item.sha256,
            "endpoints": item.endpoints,
            "statuses": item.statuses,
        }
    recorded["files"] = dict(sorted(recorded["files"].items()))
    path.write_text(json.dumps(recorded, indent=2) + "\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="import_oml", description=__doc__.split("\n")[0])
    parser.add_argument("source_dir", type=Path, help="OML tests/data/auth_answers")
    parser.add_argument("data_root", type=Path, help="muninn benchmarks folder")
    parser.add_argument("--set", dest="answer_set", default="dev", choices=ANSWER_SETS)
    parser.add_argument("--cases", nargs="+", default=list(DEFAULT_CASES), metavar="CASE")
    options = parser.parse_args(argv)
    try:
        imported = import_cases(
            options.source_dir, options.data_root, options.answer_set, options.cases
        )
    except ImportFailedError as error:
        sys.stderr.write(f"error: {error}\n")
        return 1
    for item in imported:
        counts = ", ".join(f"{status} {count}" for status, count in item.statuses.items())
        sys.stdout.write(
            f"{item.case}: {item.endpoints} endpoints ({counts}), snapshot {item.snapshot_kind}\n"
        )
    total = sum(item.endpoints for item in imported)
    sys.stdout.write(
        f"Imported {len(imported)} file(s), {total} endpoints, into "
        f"{options.data_root / options.answer_set}\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
