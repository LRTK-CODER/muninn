import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

CHECKOUT = Path(__file__).resolve().parents[3]
if (CHECKOUT / "benchmarks").is_dir() and str(CHECKOUT) not in sys.path:
    sys.path.insert(0, str(CHECKOUT))

from benchmarks.scoring.answers import ANSWER_SETS, AnswerFormatError, Case, load_cases  # noqa: E402
from benchmarks.scoring.history import ScoreHistory, ScoreRecord  # noqa: E402
from benchmarks.scoring.runs import (  # noqa: E402
    RunNotScorableError,
    ScorableRun,
    SkippedRun,
    check_scorable,
    human_nodes,
    latest_scorable_run,
)
from benchmarks.scoring.score import CaseScore, Counts, Outcome, score_case  # noqa: E402
from benchmarks.scoring.sources import SourceFetchError, fetch_source  # noqa: E402
from muninn.adapters.paths import muninn_home  # noqa: E402
from muninn.adapters.run_store import LocalRunStore  # noqa: E402
from muninn.cli.common import fail  # noqa: E402
from muninn.core.errors import RunNotFoundError  # noqa: E402
from muninn.core.ports import RunStore  # noqa: E402

bench_app = typer.Typer(name="bench", help="Score runs against the answers.", no_args_is_help=True)

DEFAULT_DATA_ROOT = CHECKOUT / "benchmarks"
SET_HELP = f"Answer set: {' or '.join(ANSWER_SETS)}."
DATA_ROOT_HELP = "Folder that holds <set>/answers/*.json."

SetOption = Annotated[str, typer.Option("--set", help=SET_HELP)]
DataRootOption = Annotated[Path, typer.Option(help=DATA_ROOT_HELP, file_okay=False)]


@bench_app.command("run")
def run_benchmark(
    answer_set: SetOption = "dev",
    run_id: Annotated[
        str | None,
        typer.Option("--run", metavar="RUN", help="Score this run instead of each latest run."),
    ] = None,
    data_root: DataRootOption = DEFAULT_DATA_ROOT,
) -> None:
    home = muninn_home()
    store = LocalRunStore(home)
    history = ScoreHistory(home)
    cases = _cases(data_root, answer_set)
    if run_id is None:
        picked, notes = _latest_runs(store, cases)
    else:
        picked, notes = [_requested_run(store, cases, run_id)], []
    scored: list[Scored] = []
    for case, found in picked:
        score = score_case(case, found.result)
        matches = found.run.source_snapshot == case.snapshot
        history.save(found.run.id, answer_set, case.id, score.counts, snapshot_matches=matches)
        scored.append(Scored(found.run.id, score, matches))
    for note in notes:
        typer.echo(note, err=True)
    if not scored:
        fail(f"no run to score in the {answer_set} set")
    _print_scores(scored)
    for entry in scored:
        if not entry.snapshot_matches:
            typer.echo(
                f"Warning: run {entry.run_id} was made from a source that is not the one "
                f"the {entry.score.case_id} answers pin.",
                err=True,
            )
    if answer_set == "dev":
        _print_misses([entry.score for entry in scored])


@bench_app.command("report")
def report(
    answer_set: Annotated[str | None, typer.Option("--set", help="Only this answer set.")] = None,
    case_id: Annotated[str | None, typer.Option("--case", help="Only this case.")] = None,
) -> None:
    home = muninn_home()
    store = LocalRunStore(home)
    records = ScoreHistory(home).list_scores(answer_set, case_id)
    touched = {record.run_id for record in records if human_nodes(store, record.run_id)}
    shown = [record for record in records if record.run_id not in touched]
    if not shown:
        typer.echo("No scores.")
    else:
        _print_history(shown)
    if touched:
        typer.echo(
            f"Left out {len(touched)} run(s) with a human message: {', '.join(sorted(touched))}"
        )


@bench_app.command("fetch")
def fetch(
    cases: Annotated[
        list[str] | None, typer.Argument(help="Case ids. Default: every case.")
    ] = None,
    answer_set: SetOption = "dev",
    data_root: DataRootOption = DEFAULT_DATA_ROOT,
) -> None:
    chosen = _cases(data_root, answer_set)
    if cases:
        unknown = sorted(set(cases) - {case.id for case in chosen})
        if unknown:
            fail(f"no such case in the {answer_set} set: {', '.join(unknown)}")
        chosen = [case for case in chosen if case.id in cases]
    for case in chosen:
        try:
            fetched = fetch_source(case, muninn_home())
        except SourceFetchError as error:
            fail(str(error))
        typer.echo(f"{case.id}: {fetched.tree} (content-sha256:{fetched.content_sha256})")


@dataclass(frozen=True, slots=True)
class Scored:
    run_id: str
    score: CaseScore
    snapshot_matches: bool


def _cases(data_root: Path, answer_set: str) -> list[Case]:
    try:
        cases = load_cases(data_root, answer_set)
    except AnswerFormatError as error:
        fail(str(error))
    if not cases:
        fail(f"no answers in {data_root / answer_set / 'answers'}")
    return cases


def _latest_runs(
    store: RunStore, cases: list[Case]
) -> tuple[list[tuple[Case, ScorableRun]], list[str]]:
    picked: list[tuple[Case, ScorableRun]] = []
    notes: list[str] = []
    for case in cases:
        found, skipped = latest_scorable_run(store, case)
        notes.extend(_skip_note(case, skip) for skip in skipped)
        if found is None:
            notes.append(f"Case {case.id}: no run to score (project {case.id!r}).")
        else:
            picked.append((case, found))
    return picked, notes


def _skip_note(case: Case, skip: SkippedRun) -> str:
    return f"Case {case.id}: skipped. {skip.reason}"


def _requested_run(store: RunStore, cases: list[Case], run_id: str) -> tuple[Case, ScorableRun]:
    try:
        run = store.get_run(run_id)
    except RunNotFoundError as error:
        fail(str(error))
    matching = [case for case in cases if case.id == run.project]
    if not matching:
        known = ", ".join(case.id for case in cases)
        fail(f"no case for project {run.project!r} of run {run_id}; cases: {known}")
    try:
        found = check_scorable(store, run)
    except RunNotScorableError as error:
        fail(str(error))
    return matching[0], found


def _print_scores(scored: list[Scored]) -> None:
    table = Table(
        "Case",
        "Run",
        "Recall",
        "Precision",
        "Unknown",
        "False public",
        "False auth",
        "Missing",
        "Extra",
        "Source",
    )
    table.columns[1].overflow = "fold"
    for entry in scored:
        counts = entry.score.counts
        table.add_row(
            entry.score.case_id,
            entry.run_id,
            _recall(counts),
            _precision(counts),
            str(counts.unknown),
            str(counts.false_public),
            str(counts.false_authenticated),
            str(counts.missing),
            str(counts.extra),
            "ok" if entry.snapshot_matches else "differs",
        )
    Console().print(table)


def _print_misses(scores: list[CaseScore]) -> None:
    for score in scores:
        misses = [o for o in score.outcomes if o.outcome is not Outcome.CORRECT]
        if not misses and not score.extras:
            continue
        typer.echo(f"\n{score.case_id}: not matched")
        for miss in misses:
            method, path = miss.key
            said = miss.claim or "not reported"
            typer.echo(f"  {method} {path}: answer {miss.answer}, muninn {said}")
        for (method, path), claim in score.extras:
            typer.echo(f"  {method} {path}: not in the answers, muninn {claim}")


def _print_history(records: list[ScoreRecord]) -> None:
    table = Table(
        "Run",
        "Set",
        "Case",
        "Started",
        "Recall",
        "Change",
        "Precision",
        "Unknown",
        "Cost",
        "Tokens in/out",
        "Time",
        "Source",
        "Note",
    )
    table.columns[0].overflow = "fold"
    previous: dict[tuple[str, str], float | None] = {}
    for record in records:
        recall = record.counts.recall
        before = previous.get((record.set_name, record.case_id))
        previous[(record.set_name, record.case_id)] = recall
        table.add_row(
            record.run_id,
            record.set_name,
            record.case_id,
            record.started_at.strftime("%Y-%m-%d %H:%M"),
            _recall(record.counts),
            "-" if recall is None or before is None else f"{(recall - before) * 100:+.0f}pp",
            _precision(record.counts),
            str(record.counts.unknown),
            f"${record.cost_usd:.2f}" if record.cost_usd else "-",
            f"{record.input_tokens}/{record.output_tokens}",
            _seconds(record.seconds),
            "ok" if record.snapshot_matches else "differs",
            record.note or "",
        )
    Console().print(table)


def _recall(counts: Counts) -> str:
    return _ratio(counts.public_caught, counts.public_total)


def _precision(counts: Counts) -> str:
    return _ratio(counts.public_caught, counts.public_caught + counts.false_public)


def _ratio(part: int, whole: int) -> str:
    return "-" if whole == 0 else f"{part}/{whole} ({part / whole:.0%})"


def _seconds(value: float | None) -> str:
    if value is None:
        return "-"
    minutes, seconds = divmod(round(value), 60)
    return f"{minutes}m{seconds:02d}s" if minutes else f"{seconds}s"
