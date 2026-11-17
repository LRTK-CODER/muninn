import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

CHECKOUT = Path(__file__).resolve().parents[3]
if (CHECKOUT / "benchmarks").is_dir() and str(CHECKOUT) not in sys.path:
    sys.path.insert(0, str(CHECKOUT))

from benchmarks.scoring.answers import (  # noqa: E402
    ANSWER_SETS,
    AnswerFormatError,
    Case,
    answers_dir,
    load_cases,
)
from benchmarks.scoring.history import ScoreHistory, ScoreRecord  # noqa: E402
from benchmarks.scoring.runs import (  # noqa: E402
    RunNotScorableError,
    ScorableFindingsRun,
    ScorableRun,
    SkippedRun,
    check_scorable,
    check_scorable_findings,
    human_nodes,
    latest_scorable_findings_run,
    latest_scorable_run,
)
from benchmarks.scoring.score import CaseScore, Counts, Outcome, score_case  # noqa: E402
from benchmarks.scoring.sources import (  # noqa: E402
    FetchedSource,
    SourceFetchError,
    fetch_source,
    fetch_vulnerability_source,
)
from benchmarks.scoring.vulnerabilities import (  # noqa: E402
    VulnerabilityCase,
    load_vulnerability_cases,
    vulnerabilities_dir,
)
from benchmarks.scoring.vulnerability_score import score_vulnerabilities  # noqa: E402
from muninn.adapters.paths import muninn_home  # noqa: E402
from muninn.adapters.run_store import LocalRunStore  # noqa: E402
from muninn.cli.bench_scan import (  # noqa: E402
    HALTS,
    PASSES,
    CaseScan,
    ScanResult,
    ScanSetup,
    base_runs,
    print_scans,
    scan_project,
    succeeded_runs,
)
from muninn.cli.bench_vulnerabilities import (  # noqa: E402
    ScoredVulnerabilities,
    print_vulnerability_history,
    print_vulnerability_misses,
    print_vulnerability_repeats,
    print_vulnerability_scores,
    print_vulnerability_totals,
    ratio_text,
    seconds_text,
)
from muninn.cli.common import cost_text, fail, local_time, model_provider, total_cost  # noqa: E402
from muninn.cli.project import ProjectCreateError, create_project  # noqa: E402
from muninn.cli.run import INTERRUPTED_EXIT_CODE  # noqa: E402
from muninn.core.errors import FlowLoadError, ModelUnavailableError, RunNotFoundError  # noqa: E402
from muninn.core.flow import Flow, load_flow, resolve_flow  # noqa: E402
from muninn.core.models import Billing  # noqa: E402
from muninn.core.ports import RunStore  # noqa: E402

bench_app = typer.Typer(name="bench", help="Score runs against the answers.", no_args_is_help=True)

DEFAULT_DATA_ROOT = CHECKOUT / "benchmarks"
DEFAULT_SCAN_FLOW = "detect"
SET_HELP = f"Answer set: {' or '.join(ANSWER_SETS)}."
DATA_ROOT_HELP = "Folder that holds <set>/answers/*.json and <set>/vulnerabilities/*.json."

SetOption = Annotated[str, typer.Option("--set", help=SET_HELP)]
DataRootOption = Annotated[Path, typer.Option(help=DATA_ROOT_HELP, file_okay=False)]


@dataclass(frozen=True, slots=True)
class Scored:
    run_id: str
    flow_name: str
    score: CaseScore
    snapshot_matches: bool


@bench_app.command("run")
def run_benchmark(
    answer_set: SetOption = "dev",
    run_id: Annotated[
        str | None,
        typer.Option("--run", metavar="RUN", help="Score this run instead of each latest run."),
    ] = None,
    label: Annotated[
        str | None,
        typer.Option(
            help="Score every run with this label and show the mean and range per case. "
            "Vulnerabilities only."
        ),
    ] = None,
    data_root: DataRootOption = DEFAULT_DATA_ROOT,
) -> None:
    home = muninn_home()
    store = LocalRunStore(home)
    history = ScoreHistory(home)
    auth_cases, vulnerability_cases = _cases(data_root, answer_set)
    if label is not None:
        _run_labeled(store, history, answer_set, vulnerability_cases, label, run_id)
        return
    if run_id is None:
        auth_picked, notes = _latest_runs(store, auth_cases)
        vulnerability_picked, vulnerability_notes = _latest_findings_runs(
            store, vulnerability_cases
        )
        notes.extend(vulnerability_notes)
    else:
        auth_picked, vulnerability_picked, notes = _requested_run(
            store, auth_cases, vulnerability_cases, run_id
        )
    scored = _score_auth(history, answer_set, auth_picked)
    vulnerability_scored = _score_vulnerabilities(store, history, answer_set, vulnerability_picked)
    for note in notes:
        typer.echo(note, err=True)
    if not scored and not vulnerability_scored:
        fail(f"no run to score in the {answer_set} set")
    if scored:
        _print_scores(scored)
    if vulnerability_scored:
        print_vulnerability_scores(vulnerability_scored)
        print_vulnerability_totals(vulnerability_scored)
    for entry in scored:
        if not entry.snapshot_matches:
            typer.echo(
                f"Warning: run {entry.run_id} was made from a source that is not the one "
                f"the {entry.score.case_id} answers pin.",
                err=True,
            )
    if answer_set == "dev":
        _print_misses([entry.score for entry in scored])
        print_vulnerability_misses(vulnerability_scored)


def _run_labeled(  # noqa: PLR0913
    store: RunStore,
    history: ScoreHistory,
    answer_set: str,
    cases: list[VulnerabilityCase],
    label: str,
    run_id: str | None,
) -> None:
    if run_id is not None:
        fail("--run and --label cannot be used together")
    picked: list[tuple[VulnerabilityCase, ScorableFindingsRun]] = []
    for case in cases:
        runs = [run for run in store.list_runs(case.id) if run.note == label]
        if not runs:
            typer.echo(f"Vulnerability case {case.id}: no run labeled {label!r}.", err=True)
        for run in runs:
            try:
                picked.append((case, check_scorable_findings(store, run)))
            except RunNotScorableError as error:
                typer.echo(f"Vulnerability case {case.id}: skipped. {error}", err=True)
    scored = _score_vulnerabilities(store, history, answer_set, picked)
    if not scored:
        fail(f"no run labeled {label!r} to score in the {answer_set} set")
    print_vulnerability_scores(scored)
    scored_ids = {entry.case.id for entry in scored}
    print_vulnerability_repeats(scored, [case.id for case in cases if case.id not in scored_ids])


def _score_auth(
    history: ScoreHistory, answer_set: str, picked: list[tuple[Case, ScorableRun]]
) -> list[Scored]:
    scored: list[Scored] = []
    for case, found in picked:
        score = score_case(case, found.result)
        matches = found.run.source_snapshot == case.snapshot
        history.save(found.run.id, answer_set, case.id, score.counts, snapshot_matches=matches)
        scored.append(Scored(found.run.id, found.run.flow_name, score, matches))
    return scored


def _score_vulnerabilities(
    store: RunStore,
    history: ScoreHistory,
    answer_set: str,
    picked: list[tuple[VulnerabilityCase, ScorableFindingsRun]],
) -> list[ScoredVulnerabilities]:
    scored: list[ScoredVulnerabilities] = []
    for case, found in picked:
        score = score_vulnerabilities(case, found.result)
        history.save_vulnerabilities(found.run.id, answer_set, case.id, score.counts)
        cost, billings = _run_cost(store, found.run.id)
        scored.append(
            ScoredVulnerabilities(found.run.id, found.run.flow_name, case, score, cost, billings)
        )
    return scored


@bench_app.command("report")
def report(
    answer_set: Annotated[str | None, typer.Option("--set", help="Only this answer set.")] = None,
    case_id: Annotated[str | None, typer.Option("--case", help="Only this case.")] = None,
) -> None:
    home = muninn_home()
    store = LocalRunStore(home)
    scores = ScoreHistory(home)
    records = scores.list_scores(answer_set, case_id)
    vulnerability_records = scores.list_vulnerability_scores(answer_set, case_id)
    run_ids = {record.run_id for record in records}
    run_ids |= {record.run_id for record in vulnerability_records}
    touched = {run_id for run_id in run_ids if human_nodes(store, run_id)}
    shown = [record for record in records if record.run_id not in touched]
    vulnerability_shown = [
        record for record in vulnerability_records if record.run_id not in touched
    ]
    if not shown and not vulnerability_shown:
        typer.echo("No scores.")
    if shown:
        _print_history(shown)
    if vulnerability_shown:
        print_vulnerability_history(vulnerability_shown)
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
    for case in _chosen_cases(data_root, answer_set, cases):
        try:
            fetched = _fetch_case(case)
        except SourceFetchError as error:
            fail(str(error))
        typer.echo(f"{case.id}: {fetched.tree} (content-sha256:{fetched.content_sha256})")


@bench_app.command("scan")
def scan(  # noqa: PLR0913
    ctx: typer.Context,
    cases: Annotated[
        list[str] | None, typer.Argument(help="Case ids. Default: every case.")
    ] = None,
    answer_set: SetOption = "dev",
    flow: Annotated[
        str, typer.Option(help="Flow file, or the name of a bundled flow.")
    ] = DEFAULT_SCAN_FLOW,
    *,
    again: Annotated[
        bool, typer.Option("--again", help="Start a new run even if the case was scanned.")
    ] = False,
    label: Annotated[
        str | None,
        typer.Option(help="Label the runs and count only runs with this label."),
    ] = None,
    runs: Annotated[
        int | None,
        typer.Option(min=1, help="Succeeded runs wanted per case. Needs --label."),
    ] = None,
    data_root: DataRootOption = DEFAULT_DATA_ROOT,
) -> None:
    _require_text("--label", label)
    if runs is not None and label is None:
        fail("--runs needs --label, so that the runs to count are the ones with that label")
    if runs is not None and again:
        fail("--again and --runs cannot be used together; --runs already says how many runs")
    chosen = _chosen_cases(data_root, answer_set, cases)
    try:
        loaded = load_flow(resolve_flow(flow))
    except FlowLoadError as error:
        fail(str(error))
    setup = ScanSetup(
        store=LocalRunStore(muninn_home()),
        provider=model_provider(ctx),
        flow=loaded,
        again=again,
        label=label,
    )
    target = runs or 1
    try:
        scans = _scan_passes(
            chosen, target, lambda case, number: _scan_case(setup, case, answer_set, number)
        )
    except ModelUnavailableError as error:
        fail(str(error))
    done = succeeded_runs(setup, [case.id for case in chosen]) if label is not None else None
    print_scans(scans, done, target)
    if any(entry.result is ScanResult.INTERRUPTED for entry in scans):
        raise typer.Exit(INTERRUPTED_EXIT_CODE)
    if any(entry.result not in PASSES for entry in scans):
        raise typer.Exit(1)


@bench_app.command("rerun")
def rerun(  # noqa: PLR0913
    ctx: typer.Context,
    cases: Annotated[
        list[str] | None, typer.Argument(help="Case ids. Default: every case.")
    ] = None,
    *,
    label: Annotated[
        str, typer.Option(help="Label of the scans to rerun. Only their succeeded runs count.")
    ],
    from_node: Annotated[
        str, typer.Option("--from", metavar="NODE", help="Node to start again from.")
    ],
    new_label: Annotated[str, typer.Option("--as", metavar="LABEL", help="Label of the new runs.")],
    answer_set: SetOption = "dev",
    flow: Annotated[
        str, typer.Option(help="Flow file, or the name of a bundled flow, with the changes.")
    ] = DEFAULT_SCAN_FLOW,
    data_root: DataRootOption = DEFAULT_DATA_ROOT,
) -> None:
    _require_text("--label", label)
    _require_text("--as", new_label)
    if new_label == label:
        fail("--as must differ from --label, so that the new runs can be told from the old ones")
    chosen = _chosen_cases(data_root, answer_set, cases)
    loaded = _flow_with_node(flow, from_node)
    setup = ScanSetup(
        store=LocalRunStore(muninn_home()),
        provider=model_provider(ctx),
        flow=loaded,
        again=False,
        label=new_label,
        base=label,
        rerun_from=from_node,
    )
    skipped, runnable = _rerunnable(setup, chosen)
    wanted = {case.id: len(base_runs(setup, case.id)) for case in runnable}

    def rerun_case(case: Case | VulnerabilityCase, number: int) -> list[CaseScan]:
        if number > wanted[case.id]:
            return []
        return scan_project(setup, setup.store.get_project(case.id), number)

    try:
        scans = _scan_passes(runnable, max(wanted.values(), default=0), rerun_case)
    except ModelUnavailableError as error:
        fail(str(error))
    print_scans([*skipped, *scans], succeeded_runs(setup, list(wanted)), wanted)
    if any(entry.result is ScanResult.INTERRUPTED for entry in scans):
        raise typer.Exit(INTERRUPTED_EXIT_CODE)
    if any(entry.result not in PASSES for entry in scans):
        raise typer.Exit(1)


def _flow_with_node(flow: str, node: str) -> Flow:
    try:
        loaded = load_flow(resolve_flow(flow))
    except FlowLoadError as error:
        fail(str(error))
    ids = [each.id for each in loaded.nodes]
    if node not in ids:
        fail(f"flow {loaded.name!r} has no node {node!r}; nodes: {', '.join(ids)}")
    return loaded


def _rerunnable(
    setup: ScanSetup, chosen: list[Case | VulnerabilityCase]
) -> tuple[list[CaseScan], list[Case | VulnerabilityCase]]:
    projects = {project.name for project in setup.store.list_projects()}
    skipped: list[CaseScan] = []
    runnable: list[Case | VulnerabilityCase] = []
    for case in chosen:
        if case.id not in projects:
            typer.echo(f"case {case.id}: no project, nothing to rerun", err=True)
            skipped.append(CaseScan(case.id, ScanResult.NO_PROJECT))
        elif not base_runs(setup, case.id):
            typer.echo(f"case {case.id}: no succeeded run labeled {setup.base!r}", err=True)
            skipped.append(CaseScan(case.id, ScanResult.NO_BASE_RUNS))
        else:
            runnable.append(case)
    return skipped, runnable


def _scan_passes(
    chosen: list[Case | VulnerabilityCase],
    target: int,
    scan_case: Callable[[Case | VulnerabilityCase, int], list[CaseScan]],
) -> list[CaseScan]:
    scans: list[CaseScan] = []
    blocked: set[str] = set()
    for number in range(1, target + 1):
        for case in chosen:
            if case.id in blocked:
                continue
            made = scan_case(case, number)
            if not made:
                continue
            scans.extend(made)
            if made[-1].result in HALTS:
                return scans
            if made[-1].result not in PASSES:
                blocked.add(case.id)
    return scans


def _scan_case(
    setup: ScanSetup, case: Case | VulnerabilityCase, answer_set: str, target: int
) -> list[CaseScan]:
    if any(project.name == case.id for project in setup.store.list_projects()):
        return scan_project(setup, setup.store.get_project(case.id), target)
    try:
        project = create_project(case.id, _fetch_case(case).tree.resolve())
    except (SourceFetchError, ProjectCreateError) as error:
        what = "fetch the source" if isinstance(error, SourceFetchError) else "create the project"
        # Holdout repository URLs, git errors and paths would tell a model which app it is scanning.
        reason = "" if answer_set == "holdout" else f": {error}"
        typer.echo(f"case {case.id}: could not {what}{reason}", err=True)
        return [CaseScan(case.id, ScanResult.NOT_FETCHED)]
    typer.echo(f"case {case.id}: created the project", err=True)
    return scan_project(setup, project, target)


def _require_text(option: str, value: str | None) -> None:
    if value is not None and not value.strip():
        fail(f"{option} must not be empty")


def _chosen_cases(
    data_root: Path, answer_set: str, cases: list[str] | None
) -> list[Case | VulnerabilityCase]:
    auth_cases, vulnerability_cases = _cases(data_root, answer_set)
    # A case id that has both kinds of answers is one project, so its pinned auth source is used.
    auth_ids = {case.id for case in auth_cases}
    chosen: list[Case | VulnerabilityCase] = [
        *auth_cases,
        *(case for case in vulnerability_cases if case.id not in auth_ids),
    ]
    if cases:
        unknown = sorted(set(cases) - {case.id for case in chosen})
        if unknown:
            fail(f"no such case in the {answer_set} set: {', '.join(unknown)}")
        chosen = [case for case in chosen if case.id in cases]
    return chosen


def _fetch_case(case: Case | VulnerabilityCase) -> FetchedSource:
    if isinstance(case, Case):
        return fetch_source(case, muninn_home())
    return fetch_vulnerability_source(case, muninn_home())


def _cases(data_root: Path, answer_set: str) -> tuple[list[Case], list[VulnerabilityCase]]:
    try:
        auth_cases = load_cases(data_root, answer_set)
        vulnerability_cases = load_vulnerability_cases(data_root, answer_set)
    except AnswerFormatError as error:
        fail(str(error))
    if not auth_cases and not vulnerability_cases:
        fail(
            f"no answers in {answers_dir(data_root, answer_set)} "
            f"or {vulnerabilities_dir(data_root, answer_set)}"
        )
    return auth_cases, vulnerability_cases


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


def _latest_findings_runs(
    store: RunStore, cases: list[VulnerabilityCase]
) -> tuple[list[tuple[VulnerabilityCase, ScorableFindingsRun]], list[str]]:
    picked: list[tuple[VulnerabilityCase, ScorableFindingsRun]] = []
    notes: list[str] = []
    for case in cases:
        found, skipped = latest_scorable_findings_run(store, case)
        notes.extend(f"Vulnerability case {case.id}: skipped. {skip.reason}" for skip in skipped)
        if found is None:
            notes.append(f"Vulnerability case {case.id}: no run to score (project {case.id!r}).")
        else:
            picked.append((case, found))
    return picked, notes


def _requested_run(
    store: RunStore,
    auth_cases: list[Case],
    vulnerability_cases: list[VulnerabilityCase],
    run_id: str,
) -> tuple[
    list[tuple[Case, ScorableRun]],
    list[tuple[VulnerabilityCase, ScorableFindingsRun]],
    list[str],
]:
    try:
        run = store.get_run(run_id)
    except RunNotFoundError as error:
        fail(str(error))
    auth_matching = [case for case in auth_cases if case.id == run.project]
    vulnerability_matching = [case for case in vulnerability_cases if case.id == run.project]
    if not auth_matching and not vulnerability_matching:
        known = ", ".join(
            sorted({case.id for case in auth_cases} | {case.id for case in vulnerability_cases})
        )
        fail(f"no case for project {run.project!r} of run {run_id}; cases: {known}")
    reasons: list[str] = []
    auth_picked: list[tuple[Case, ScorableRun]] = []
    vulnerability_picked: list[tuple[VulnerabilityCase, ScorableFindingsRun]] = []
    try:
        auth_picked = [(case, check_scorable(store, run)) for case in auth_matching]
    except RunNotScorableError as error:
        reasons.append(str(error))
    try:
        vulnerability_picked = [
            (case, check_scorable_findings(store, run)) for case in vulnerability_matching
        ]
    except RunNotScorableError as error:
        reasons.append(str(error))
    if not auth_picked and not vulnerability_picked:
        fail("; ".join(dict.fromkeys(reasons)))
    return auth_picked, vulnerability_picked, list(dict.fromkeys(reasons))


def _run_cost(store: RunStore, run_id: str) -> tuple[float | None, frozenset[Billing | None]]:
    nodes = store.list_node_runs(run_id)
    return total_cost(node.cost_usd for node in nodes), frozenset(node.billing for node in nodes)


def _print_scores(scored: list[Scored]) -> None:
    table = Table(
        "Case",
        "Run",
        "Flow",
        "Recall",
        "Precision",
        "Unknown",
        "False public",
        "False auth",
        "Missing",
        "Extra",
        "Source",
        title="Authentication",
        title_justify="left",
    )
    table.columns[1].overflow = "fold"
    for entry in scored:
        counts = entry.score.counts
        table.add_row(
            entry.score.case_id,
            entry.run_id,
            entry.flow_name,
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
        "Flow",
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
        title="Authentication",
        title_justify="left",
    )
    table.columns[0].overflow = "fold"
    previous: dict[tuple[str, str], float | None] = {}
    for record in records:
        facts = record.run
        recall = record.counts.recall
        before = previous.get((record.set_name, record.case_id))
        previous[(record.set_name, record.case_id)] = recall
        table.add_row(
            record.run_id,
            facts.flow_name,
            record.set_name,
            record.case_id,
            local_time(facts.started_at),
            _recall(record.counts),
            "-" if recall is None or before is None else f"{(recall - before) * 100:+.0f}pp",
            _precision(record.counts),
            str(record.counts.unknown),
            cost_text(facts.cost_usd, facts.billings),
            f"{facts.input_tokens}/{facts.output_tokens}",
            seconds_text(facts.seconds),
            "ok" if record.snapshot_matches else "differs",
            facts.note or "",
        )
    Console().print(table)


def _recall(counts: Counts) -> str:
    return ratio_text(counts.public_caught, counts.public_total)


def _precision(counts: Counts) -> str:
    return ratio_text(counts.public_caught, counts.public_caught + counts.false_public)
