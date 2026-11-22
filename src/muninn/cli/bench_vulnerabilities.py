from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

import typer
from rich.console import Console
from rich.table import Table

from benchmarks.scoring.history import VulnerabilityRecord
from benchmarks.scoring.vulnerabilities import Entry, VulnerabilityCase
from benchmarks.scoring.vulnerability_score import (
    FindingOutcome,
    ListScores,
    VulnerabilityCounts,
    VulnerabilityScore,
)
from muninn.cli.common import cost_text, format_seconds, local_time
from muninn.cli.history_table import print_history
from muninn.core.models import Billing


@dataclass(frozen=True, slots=True)
class ScoredVulnerabilities:
    run_id: str
    flow_name: str
    case: VulnerabilityCase
    score: VulnerabilityScore
    cost_usd: float | None
    billings: frozenset[Billing | None]


def ratio_text(part: int, whole: int) -> str:
    return "-" if whole == 0 else f"{part}/{whole} ({part / whole:.0%})"


def seconds_text(value: float | None) -> str:
    return "-" if value is None else format_seconds(value)


def _f3_text(counts: VulnerabilityCounts) -> str:
    return "-" if counts.f3 is None else f"{counts.f3:.2f}"


def _recall_text(counts: VulnerabilityCounts) -> str:
    return ratio_text(counts.tp, counts.tp + counts.fn)


def _precision_text(counts: VulnerabilityCounts) -> str:
    return ratio_text(counts.tp, counts.tp + counts.fp)


def _fp_text(counts: VulnerabilityCounts) -> str:
    return f"{counts.fp} ({counts.fp_trap}/{counts.fp_unlisted})"


def _table(title: str, *columns: str) -> Table:
    return Table(*columns, title=title, title_justify="left")


def print_vulnerability_scores(scored: list[ScoredVulnerabilities]) -> None:
    table = _table(
        "Vulnerabilities",
        "Case",
        "Run",
        "Flow",
        "Findings",
        "TP",
        "FP (trap/unlisted)",
        "FN",
        "Withheld",
        "Recall",
        "Precision",
        "F3",
        "Cost",
    )
    table.columns[1].overflow = "fold"
    for entry in scored:
        counts = entry.score.counts
        table.add_row(
            entry.case.id,
            entry.run_id,
            entry.flow_name,
            str(counts.findings),
            str(counts.tp),
            _fp_text(counts),
            str(counts.fn),
            str(counts.withheld),
            _recall_text(counts),
            _precision_text(counts),
            _f3_text(counts),
            cost_text(entry.cost_usd, entry.billings),
        )
    Console().print(table)


def print_vulnerability_totals(scored: list[ScoredVulnerabilities]) -> None:
    by_author: defaultdict[str, list[VulnerabilityCounts]] = defaultdict(list)
    for entry in scored:
        by_author[entry.case.author].append(entry.score.counts)
    table = _table(
        "Vulnerabilities by app author model",
        "Author model",
        "Cases",
        "Findings",
        "TP",
        "FP (trap/unlisted)",
        "FN",
        "Withheld",
        "Recall",
        "Precision",
        "F3",
    )
    for author, parts in sorted(by_author.items()):
        table.add_row(*_totals_row(author, parts))
    table.add_section()
    table.add_row(*_totals_row("all", [entry.score.counts for entry in scored]))
    Console().print(table)


def print_vulnerability_lists(scored: list[ScoredVulnerabilities]) -> None:
    """The two lists of decision 0040, each scored against its own answers, over all runs."""
    parts = [entry.score.lists for entry in scored if entry.score.lists is not None]
    if not parts:
        return
    total = ListScores.total(parts)
    table = _table(
        "Vulnerabilities by list, all runs added",
        "List",
        "Runs",
        "Findings",
        "TP",
        "FP (trap/unlisted)",
        "FN",
        "Recall",
        "Precision",
        "F3",
    )
    for column in table.columns:
        column.overflow = "fold"
    for name, counts in (("Findings list", total.findings), ("Hardening list", total.hardening)):
        table.add_row(
            name,
            str(len(parts)),
            str(counts.findings),
            str(counts.tp),
            _fp_text(counts),
            str(counts.fn),
            _percent_text(counts.recall),
            _percent_text(counts.precision),
            "-" if counts.f3 is None else f"{counts.f3:.3f}",
        )
    Console().print(table)


def _percent_text(value: float | None) -> str:
    return "-" if value is None else f"{value:.1%}"


def print_vulnerability_repeats(
    scored: list[ScoredVulnerabilities], unscored: list[str] | None = None
) -> None:
    by_case: dict[str, list[VulnerabilityCounts]] = {}
    costs: dict[str, list[float | None]] = {}
    for entry in scored:
        by_case.setdefault(entry.case.id, []).append(entry.score.counts)
        costs.setdefault(entry.case.id, []).append(entry.cost_usd)
    table = _table(
        "Vulnerabilities over repeated runs, mean (min..max)",
        "Case",
        "Runs",
        "Recall",
        "Precision",
        "F3",
        "Cost per run",
    )
    for case_id, parts in by_case.items():
        cost = _spread(costs[case_id], ".2f")
        table.add_row(case_id, str(len(parts)), *_spread_row(parts), f"${cost}")
    passes = [VulnerabilityCounts.total(parts) for parts in zip(*by_case.values(), strict=False)]
    if unscored:
        passes = []
    table.add_section()
    table.add_row("all, per pass", str(len(passes)), *_spread_row(passes), "")
    Console().print(table)
    if unscored:
        typer.echo(
            f"No complete pass: no scored run for {', '.join(unscored)}, so there is no set total.",
            err=True,
        )
    if len({len(parts) for parts in by_case.values()}) > 1:
        typer.echo(
            f"Cases have different numbers of runs, so the per-pass total uses {len(passes)} "
            "passes, as many as the case with the fewest runs.",
            err=True,
        )


def _spread_row(parts: list[VulnerabilityCounts]) -> list[str]:
    return [
        _spread([part.recall for part in parts], ".0%"),
        _spread([part.precision for part in parts], ".0%"),
        _spread([part.f3 for part in parts], ".2f"),
    ]


def _spread(values: list[float | None], spec: str) -> str:
    known = [value for value in values if value is not None]
    if not known:
        return "-"
    mean = sum(known) / len(known)
    return f"{mean:{spec}} ({min(known):{spec}}..{max(known):{spec}})"


def _totals_row(label: str, parts: list[VulnerabilityCounts]) -> list[str]:
    counts = VulnerabilityCounts.total(parts)
    return [
        label,
        str(len(parts)),
        str(counts.findings),
        str(counts.tp),
        _fp_text(counts),
        str(counts.fn),
        str(counts.withheld),
        _recall_text(counts),
        _precision_text(counts),
        _f3_text(counts),
    ]


def _span(file: str, start: int | None, end: int | None) -> str:
    if start is None:
        return file
    return f"{file}:{start}" if end is None or end == start else f"{file}:{start}-{end}"


def _missed_text(entry: Entry) -> str:
    place = _span(entry.file, entry.location.start_line, entry.location.end_line)
    return f"{entry.id}  {place}  {entry.primary_cwe or '-'}  {entry.vulnerability_class or '-'}"


def print_vulnerability_misses(scored: Iterable[ScoredVulnerabilities]) -> None:
    for entry in scored:
        score = entry.score
        wrong = [
            result
            for result in score.results
            if result.outcome in (FindingOutcome.TRAP, FindingOutcome.UNLISTED)
        ]
        if score.missed:
            typer.echo(f"\n{score.case_id}: vulnerabilities not found")
            for missed in score.missed:
                typer.echo(f"  {_missed_text(missed)}")
        if wrong:
            typer.echo(f"\n{score.case_id}: false positives")
            for result in wrong:
                finding = result.finding
                why = "safe entry" if result.outcome is FindingOutcome.TRAP else "not in answers"
                place = f"{finding.location.file}:{finding.location.line}"
                typer.echo(f"  {place}  CWE-{finding.cwe}  {finding.kind}  {why}")


def print_vulnerability_history(records: list[VulnerabilityRecord]) -> None:
    headers = [
        "Run",
        "Flow",
        "Set",
        "Case",
        "Started",
        "Findings",
        "TP",
        "FP (trap/unlisted)",
        "FN",
        "Withheld",
        "Recall",
        "Change",
        "Precision",
        "F3",
        "Cost",
        "Tokens in/out",
        "Time",
        "Note",
    ]
    rows: list[list[str]] = []
    previous: dict[tuple[str, str], float | None] = {}
    for record in records:
        counts = record.counts
        recall = counts.recall
        before = previous.get((record.set_name, record.case_id))
        previous[(record.set_name, record.case_id)] = recall
        facts = record.run
        rows.append(
            [
                record.run_id,
                facts.flow_name,
                record.set_name,
                record.case_id,
                local_time(facts.started_at),
                str(counts.findings),
                str(counts.tp),
                _fp_text(counts),
                str(counts.fn),
                str(counts.withheld),
                _recall_text(counts),
                "-" if recall is None or before is None else f"{(recall - before) * 100:+.0f}pp",
                _precision_text(counts),
                _f3_text(counts),
                cost_text(facts.cost_usd, facts.billings),
                f"{facts.input_tokens}/{facts.output_tokens}",
                seconds_text(facts.seconds),
                facts.note or "",
            ]
        )
    print_history(
        Console(), "Vulnerabilities", headers, rows, ("Case", "Recall", "Precision", "F3")
    )
