from collections.abc import Iterable
from dataclasses import dataclass

import typer
from rich.console import Console
from rich.table import Table

from benchmarks.scoring.authorization_score import (
    AuthorizationCounts,
    AuthorizationOutcome,
    AuthorizationScore,
)
from benchmarks.scoring.history import AuthorizationRecord
from muninn.cli.bench_vulnerabilities import ratio_text, seconds_text
from muninn.cli.common import cost_text, local_time
from muninn.cli.history_table import print_history


@dataclass(frozen=True, slots=True)
class ScoredAuthorization:
    run_id: str
    flow_name: str
    score: AuthorizationScore
    snapshot_matches: bool


def _recall_text(counts: AuthorizationCounts) -> str:
    return ratio_text(counts.caught, counts.vulnerable_total)


def _precision_text(counts: AuthorizationCounts) -> str:
    return ratio_text(counts.caught, counts.caught + counts.false_alarms)


def _count_texts(counts: AuthorizationCounts) -> list[str]:
    return [
        str(counts.caught),
        str(counts.missed),
        str(counts.false_alarms),
        str(counts.not_listed),
        str(counts.outside),
    ]


def print_authorization_scores(scored: list[ScoredAuthorization]) -> None:
    table = Table(
        "Case",
        "Run",
        "Flow",
        "Recall",
        "Precision",
        "Caught",
        "Missed",
        "False alarms",
        "Not listed",
        "Outside",
        "Source",
        title="Authorization",
        title_justify="left",
    )
    table.columns[1].overflow = "fold"
    for entry in scored:
        counts = entry.score.counts
        table.add_row(
            entry.score.case_id,
            entry.run_id,
            entry.flow_name,
            _recall_text(counts),
            _precision_text(counts),
            *_count_texts(counts),
            "ok" if entry.snapshot_matches else "differs",
        )
    total = AuthorizationCounts.total(entry.score.counts for entry in scored)
    table.add_section()
    table.add_row(
        "all", "", "", _recall_text(total), _precision_text(total), *_count_texts(total), ""
    )
    Console().print(table)


def print_authorization_misses(scored: Iterable[ScoredAuthorization]) -> None:
    for entry in scored:
        score = entry.score
        for title, outcome in (
            ("authorization missed", AuthorizationOutcome.MISSED),
            ("authorization false alarms", AuthorizationOutcome.FALSE_ALARM),
        ):
            wrong = [result for result in score.results if result.outcome is outcome]
            if not wrong:
                continue
            typer.echo(f"\n{score.case_id}: {title}")
            for result in wrong:
                method, path = result.key
                note = "" if result.listed else "  (not in the controls table)"
                typer.echo(f"  {method} {path}{note}")


def print_authorization_history(records: list[AuthorizationRecord]) -> None:
    headers = [
        "Run",
        "Flow",
        "Set",
        "Case",
        "Started",
        "Recall",
        "Change",
        "Precision",
        "Caught",
        "Missed",
        "False alarms",
        "Not listed",
        "Outside",
        "Cost",
        "Tokens in/out",
        "Time",
        "Source",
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
                _recall_text(counts),
                "-" if recall is None or before is None else f"{(recall - before) * 100:+.0f}pp",
                _precision_text(counts),
                *_count_texts(counts),
                cost_text(facts.cost_usd, facts.billings),
                f"{facts.input_tokens}/{facts.output_tokens}",
                seconds_text(facts.seconds),
                "ok" if record.snapshot_matches else "differs",
                facts.note or "",
            ]
        )
    print_history(Console(), "Authorization", headers, rows, ("Case", "Recall", "Precision"))
