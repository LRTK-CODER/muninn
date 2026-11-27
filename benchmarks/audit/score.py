"""Score runs against the dev answers by place. No model call.

    uv run python -m benchmarks.audit.score <run-id> [<run-id> ...] [--json]

A run is read as a list of items. An item is one record of an audit run, or one finding of a run
of another flow: its places (file, line) and its sink, the place where the flaw lands. A place
lies in an answer when it has the same file and is within the answer's lines and LINE_TOLERANCE
more. Two readings are printed for every run.

By any place: an item is right when one of its places lies in a scored vulnerable answer. An
answer is found when a place of any item lies in it. An item that touches no such answer is
withheld when it touches an answer that is not scored, and wrong otherwise.

By sink: the matching of the product scorer without its CWE condition. An item looks only at
its sink. It takes the first scored answer that its sink hits and no earlier item took, and
prefers a vulnerable one. It is right when that answer is vulnerable and wrong when it is a trap.
With no open answer it is withheld when its sink hits an answer that is not scored, and wrong
otherwise. An item with no sink is wrong.

The output holds counts and scores, never an answer's id, file, line, CWE or class.
"""

import argparse
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

import typer

from benchmarks.scoring.answers import AnswerFormatError
from benchmarks.scoring.runs import RunNotScorableError, _check_finished, scorable_findings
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
from muninn.core.results import AuditOutput, Findings

type Place = tuple[str, int]


@dataclass(frozen=True, slots=True)
class Item:
    sink: Place | None
    places: tuple[Place, ...]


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
        if self.answers == 0 and self.right + self.wrong == 0:
            return None
        recall, precision = self.recall, self.precision
        if self.right == 0 or recall is None or precision is None:
            return 0.0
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
    for item in items:
        normalized = [(normalize_file(file), line) for file, line in item.places]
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


def score_sink(entries: Sequence[Entry], items: Sequence[Item]) -> PlaceCounts:
    scored = [entry for entry in entries if entry.is_scored]
    unsettled = [entry for entry in entries if not entry.is_scored]
    taken: set[int] = set()
    found: set[int] = set()
    right = wrong = withheld = 0
    for item in items:
        if item.sink is None:
            wrong += 1
            continue
        file, line = normalize_file(item.sink[0]), item.sink[1]
        open_answers = [
            index
            for index, entry in enumerate(scored)
            if index not in taken and hits(entry, file, line)
        ]
        if open_answers:
            best = next((i for i in open_answers if scored[i].is_vulnerable), open_answers[0])
            taken.add(best)
            if scored[best].is_vulnerable:
                right += 1
                found.add(best)
            else:
                wrong += 1
        elif any(hits(entry, file, line) for entry in unsettled):
            withheld += 1
        else:
            wrong += 1
    vulnerable = [entry for entry in scored if entry.is_vulnerable]
    return PlaceCounts(
        items=len(items),
        right=right,
        wrong=wrong,
        withheld=withheld,
        answers=len(vulnerable),
        found=len(found),
        answers_hardening=sum(1 for entry in vulnerable if is_hardening(entry)),
        found_hardening=sum(1 for index in found if is_hardening(scored[index])),
    )


def _place(raw: object) -> Place | None:
    if not isinstance(raw, dict):
        return None
    file, line = raw.get("file"), raw.get("line")
    if isinstance(line, float) and line > 0 and line.is_integer():
        line = int(line)
    if not isinstance(file, str) or not isinstance(line, int) or isinstance(line, bool):
        return None
    return normalize_file(file), line


def _unique(places: Iterable[Place | None]) -> tuple[Place, ...]:
    return tuple(dict.fromkeys(place for place in places if place is not None))


def audit_items(records: Iterable[object]) -> list[Item]:
    """The places of each record of an audit run with a counted verdict."""
    items: list[Item] = []
    for record in records:
        if not isinstance(record, dict) or record.get("verdict") not in COUNTED_VERDICTS:
            continue
        trace = [_place(entry) for entry in _listed(record.get("trace"))]
        evidence = [_place(entry) for entry in _listed(record.get("evidence"))]
        usable_trace = [place for place in trace if place is not None]
        usable_evidence = [place for place in evidence if place is not None]
        usable = usable_trace[::-1] or usable_evidence
        sink = usable[0] if usable else None
        items.append(Item(sink=sink, places=_unique([*trace, *evidence])))
    return items


def _listed(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def finding_items(findings: Findings) -> list[Item]:
    items: list[Item] = []
    for finding in findings.findings:
        sink = (normalize_file(finding.location.file), finding.location.line)
        evidence = ((normalize_file(e.file), e.line) for e in finding.evidence)
        items.append(Item(sink=sink, places=_unique([sink, *evidence])))
    return items


def _holds_no_record(store: LocalRunStore, run_id: str, node_id: str) -> bool | None:
    """Whether the saved result of an audit node counts no record, or None when it has none."""
    saved = store.read_node_result(run_id, node_id)
    if saved is None or saved.get("schema") != AuditOutput.schema_id():
        return None
    try:
        return sum(AuditOutput.from_json(saved).records.values()) == 0
    except ValueError:
        return None


def _audit_records(store: LocalRunStore, run_id: str) -> list[object] | None:
    """The records of every succeeded audit node of the run, or None when no node has any."""
    records: list[object] | None = None
    for node in store.list_node_runs(run_id):
        if node.kind != "audit" or node.status is not NodeStatus.SUCCEEDED:
            continue
        folder = store.node_output(run_id, node.node_id)
        path = None if folder is None else folder / FINDINGS_FILE
        if path is None or path.is_symlink() or not path.is_file():
            empty = _holds_no_record(store, run_id, node.node_id)
            if empty is None:
                continue
            if not empty:
                raise RunNotScoredError(
                    f"run {run_id!r}: node {node.node_id!r} counts records but has no "
                    f"{FINDINGS_FILE}"
                )
            records = records or []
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
    try:
        _check_finished(store, run)
    except RunNotScorableError as error:
        raise RunNotScoredError(str(error)) from error
    records = _audit_records(store, run_id)
    if records is not None:
        return run.project, audit_items(records)
    try:
        return run.project, finding_items(scorable_findings(store, run_id))
    except RunNotScorableError as error:
        raise RunNotScoredError(f"run {run_id!r} has neither audit records nor findings") from error


@dataclass(frozen=True, slots=True)
class Readings:
    by_sink: PlaceCounts
    by_any_place: PlaceCounts

    @classmethod
    def total(cls, parts: Iterable["Readings"]) -> "Readings":
        kept = list(parts)
        return cls(
            PlaceCounts.total(part.by_sink for part in kept),
            PlaceCounts.total(part.by_any_place for part in kept),
        )


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{100 * value:.1f}%"


def _number(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.3f}"


def _line(label: str, reading: str, counts: PlaceCounts, width: int) -> str:
    return (
        f"{label:<{width}}  {reading:<12}  items {counts.items}  right {counts.right}  "
        f"wrong {counts.wrong}  "
        f"withheld {counts.withheld}  answers found {counts.found}/{counts.answers}  "
        f"recall {_percent(counts.recall)}  precision {_percent(counts.precision)}  "
        f"F3 {_number(counts.f3)}  | recall findings-kind {_percent(counts.recall_findings)}  "
        f"hardening-kind {_percent(counts.recall_hardening)}"
    )


def _lines(label: str, readings: Readings, width: int) -> list[str]:
    return [
        _line(label, "by sink", readings.by_sink, width),
        _line(label, "by any place", readings.by_any_place, width),
    ]


def _readings_json(readings: Readings) -> dict[str, dict[str, int | float | None]]:
    return {"by_sink": _as_json(readings.by_sink), "by_any_place": _as_json(readings.by_any_place)}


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
) -> list[tuple[str, Readings]]:
    read = [(run_id, *run_items(store, run_id)) for run_id in run_ids]
    cases = _dev_cases(benchmarks)
    scored: list[tuple[str, Readings]] = []
    for run_id, project, items in read:
        if project not in cases:
            raise RunNotScoredError(f"run {run_id!r} has no dev answers for its project")
        answers = cases[project].answers.findings
        scored.append((run_id, Readings(score_sink(answers, items), score_places(answers, items))))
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

    total = Readings.total(readings for _, readings in scored)
    if args.json:
        document = {
            "runs": [{"run": run_id, **_readings_json(readings)} for run_id, readings in scored],
            "total": _readings_json(total),
        }
        typer.echo(json.dumps(document, indent=2))
        return 0
    width = max(len(run_id) for run_id, _ in scored)
    for run_id, readings in scored:
        for line in _lines(run_id, readings, width):
            typer.echo(line)
    for line in _lines("total", total, width):
        typer.echo(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
