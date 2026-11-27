"""Score runs against the dev answers by place. No model call.

    uv run python -m benchmarks.audit.score <run-id> [<run-id> ...] [--json]

A run is read as a list of items. An item is the places (file, line) of one record of an audit
run, or of one finding of a run of another flow. An item is right when one of its places lies in
a scored vulnerable answer: the same file, within the answer's lines and LINE_TOLERANCE more.
An answer is found when a place of any item lies in it. An item that touches no such answer is
withheld when it touches an answer that is not scored, and wrong otherwise. The output holds
counts and scores, never an answer's id, file, line, CWE or class.
"""

import argparse
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

import typer

from benchmarks.scoring.answers import AnswerFormatError
from benchmarks.scoring.runs import RunNotScorableError, scorable_findings
from benchmarks.scoring.vulnerabilities import (
    Entry,
    VulnerabilityCase,
    load_vulnerability_cases,
    normalize_file,
)
from benchmarks.scoring.vulnerability_score import hits, is_hardening
from muninn.adapters.paths import muninn_home
from muninn.adapters.run_store import LocalRunStore
from muninn.core.errors import RunNotFoundError
from muninn.core.models import NodeStatus, RunStatus
from muninn.core.results import Findings

type Place = tuple[str, int]
type Item = tuple[Place, ...]

BENCHMARKS = Path(__file__).resolve().parents[1]
COUNTED_VERDICTS = ("confirmed", "needs_validation")
FINDINGS_FILE = "findings.json"


class RunNotScoredError(Exception):
    pass


def _ratio(part: int, whole: int) -> float | None:
    return None if whole == 0 else part / whole


@dataclass(frozen=True, slots=True)
class PlaceCounts:
    items: int = 0
    right: int = 0
    wrong: int = 0
    withheld: int = 0
    answers: int = 0
    found: int = 0
    answers_hardening: int = 0
    found_hardening: int = 0

    @property
    def recall(self) -> float | None:
        return _ratio(self.found, self.answers)

    @property
    def precision(self) -> float | None:
        return _ratio(self.right, self.right + self.wrong)

    @property
    def f3(self) -> float | None:
        recall, precision = self.recall, self.precision
        if recall is None or precision is None or 9 * precision + recall == 0:
            return None
        return 10 * precision * recall / (9 * precision + recall)

    @property
    def recall_findings(self) -> float | None:
        return _ratio(self.found - self.found_hardening, self.answers - self.answers_hardening)

    @property
    def recall_hardening(self) -> float | None:
        return _ratio(self.found_hardening, self.answers_hardening)

    @classmethod
    def total(cls, parts: Iterable["PlaceCounts"]) -> "PlaceCounts":
        sums = dict.fromkeys((field.name for field in fields(cls)), 0)
        for part in parts:
            for name in sums:
                sums[name] += getattr(part, name)
        return cls(**sums)


def score_places(entries: Sequence[Entry], items: Sequence[Item]) -> PlaceCounts:
    vulnerable = [entry for entry in entries if entry.is_scored and entry.is_vulnerable]
    unsettled = [entry for entry in entries if not entry.is_scored]
    found: set[int] = set()
    right = wrong = withheld = 0
    for places in items:
        normalized = [(normalize_file(file), line) for file, line in places]
        hit = {
            index
            for index, entry in enumerate(vulnerable)
            if any(hits(entry, file, line) for file, line in normalized)
        }
        if hit:
            right += 1
            found |= hit
        elif any(hits(entry, file, line) for entry in unsettled for file, line in normalized):
            withheld += 1
        else:
            wrong += 1
    return PlaceCounts(
        items=len(items),
        right=right,
        wrong=wrong,
        withheld=withheld,
        answers=len(vulnerable),
        found=len(found),
        answers_hardening=sum(1 for entry in vulnerable if is_hardening(entry)),
        found_hardening=sum(1 for index in found if is_hardening(vulnerable[index])),
    )


def _place(raw: object) -> Place | None:
    if not isinstance(raw, dict):
        return None
    file, line = raw.get("file"), raw.get("line")
    if not isinstance(file, str) or not isinstance(line, int) or isinstance(line, bool):
        return None
    return normalize_file(file), line


def _unique(places: Iterable[Place | None]) -> Item:
    return tuple(dict.fromkeys(place for place in places if place is not None))


def audit_items(records: Iterable[object]) -> list[Item]:
    """The places of each record of an audit run with a counted verdict."""
    items: list[Item] = []
    for record in records:
        if not isinstance(record, dict) or record.get("verdict") not in COUNTED_VERDICTS:
            continue
        entries = [*_listed(record.get("trace")), *_listed(record.get("evidence"))]
        items.append(_unique(_place(entry) for entry in entries))
    return items


def _listed(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def finding_items(findings: Findings) -> list[Item]:
    return [
        _unique(
            [
                (normalize_file(finding.location.file), finding.location.line),
                *((normalize_file(e.file), e.line) for e in finding.evidence),
            ]
        )
        for finding in findings.findings
    ]


def _audit_records(store: LocalRunStore, run_id: str) -> list[object] | None:
    """The records of every succeeded audit node of the run, or None when no node has any file."""
    records: list[object] | None = None
    for node in store.list_node_runs(run_id):
        if node.kind != "audit" or node.status is not NodeStatus.SUCCEEDED:
            continue
        folder = store.node_output(run_id, node.node_id)
        path = None if folder is None else folder / FINDINGS_FILE
        if path is None or path.is_symlink() or not path.is_file():
            continue
        try:
            raw: Any = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise RunNotScoredError(f"run {run_id!r}: {FINDINGS_FILE} cannot be read") from error
        if not isinstance(raw, list):
            raise RunNotScoredError(f"run {run_id!r}: {FINDINGS_FILE} is not a list of records")
        records = [*(records or []), *raw]
    return records


def run_items(store: LocalRunStore, run_id: str) -> tuple[str, list[Item]]:
    """The project of a finished run and its items."""
    try:
        run = store.get_run(run_id)
    except RunNotFoundError as error:
        raise RunNotScoredError(f"run {run_id!r} does not exist") from error
    if run.status is not RunStatus.SUCCEEDED:
        raise RunNotScoredError(f"run {run_id!r} did not succeed: its status is {run.status}")
    records = _audit_records(store, run_id)
    if records is not None:
        return run.project, audit_items(records)
    try:
        return run.project, finding_items(scorable_findings(store, run_id))
    except RunNotScorableError as error:
        raise RunNotScoredError(f"run {run_id!r} has neither audit records nor findings") from error


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{100 * value:.1f}%"


def _number(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.3f}"


def _line(label: str, counts: PlaceCounts, width: int) -> str:
    return (
        f"{label:<{width}}  items {counts.items}  right {counts.right}  wrong {counts.wrong}  "
        f"withheld {counts.withheld}  answers found {counts.found}/{counts.answers}  "
        f"recall {_percent(counts.recall)}  precision {_percent(counts.precision)}  "
        f"F3 {_number(counts.f3)}  | recall findings-kind {_percent(counts.recall_findings)}  "
        f"hardening-kind {_percent(counts.recall_hardening)}"
    )


def _as_json(counts: PlaceCounts) -> dict[str, int | float | None]:
    return {
        **{field.name: getattr(counts, field.name) for field in fields(counts)},
        "recall": counts.recall,
        "precision": counts.precision,
        "f3": counts.f3,
        "recall_findings_kind": counts.recall_findings,
        "recall_hardening_kind": counts.recall_hardening,
    }


def _dev_cases(benchmarks: Path) -> dict[str, VulnerabilityCase]:
    try:
        return {case.id: case for case in load_vulnerability_cases(benchmarks, "dev")}
    except AnswerFormatError as error:
        raise RunNotScoredError("the dev answers cannot be read") from error


def score_runs(
    store: LocalRunStore, run_ids: Sequence[str], benchmarks: Path
) -> list[tuple[str, PlaceCounts]]:
    read = [(run_id, *run_items(store, run_id)) for run_id in run_ids]
    cases = _dev_cases(benchmarks)
    scored: list[tuple[str, PlaceCounts]] = []
    for run_id, project, items in read:
        if project not in cases:
            raise RunNotScoredError(f"run {run_id!r} has no dev answers for its project")
        scored.append((run_id, score_places(cases[project].answers.findings, items)))
    return scored


def main(argv: Sequence[str] | None = None, *, benchmarks: Path = BENCHMARKS) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m benchmarks.audit.score",
        description="Score runs against the dev answers by place. Prints counts and scores only.",
    )
    parser.add_argument("runs", nargs="+", metavar="RUN_ID")
    parser.add_argument("--json", action="store_true", help="print the same numbers as JSON")
    args = parser.parse_args(argv)

    try:
        scored = score_runs(LocalRunStore(muninn_home()), args.runs, benchmarks)
    except RunNotScoredError as error:
        typer.echo(str(error), err=True)
        return 1

    total = PlaceCounts.total(counts for _, counts in scored)
    if args.json:
        document = {
            "runs": [{"run": run_id, **_as_json(counts)} for run_id, counts in scored],
            "total": _as_json(total),
        }
        typer.echo(json.dumps(document, indent=2))
        return 0
    width = max(len(run_id) for run_id, _ in scored)
    for run_id, counts in scored:
        typer.echo(_line(run_id, counts, width))
    typer.echo(_line("total", total, width))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
