import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, NamedTuple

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
from benchmarks.scoring.authorization import (  # noqa: E402
    AuthorizationCase,
    authorization_dir,
    load_authorization_cases,
)
from benchmarks.scoring.authorization_score import score_endpoint_controls  # noqa: E402
from benchmarks.scoring.history import ScoreHistory, ScoreRecord  # noqa: E402
from benchmarks.scoring.runs import (  # noqa: E402
    RunNotScorableError,
    ScorableControlsRun,
    ScorableFindingsRun,
    ScorableRun,
    SkippedRun,
    check_scorable,
    check_scorable_controls,
    check_scorable_findings,
    human_nodes,
    latest_scorable_controls_run,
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
from muninn.adapters.paths import muninn_home, user_tools_dir  # noqa: E402
from muninn.adapters.run_store import LocalRunStore  # noqa: E402
from muninn.cli.bench_authorization import (  # noqa: E402
    ScoredAuthorization,
    print_authorization_history,
    print_authorization_misses,
    print_authorization_scores,
)
from muninn.cli.bench_scan import (  # noqa: E402
    HALTS,
    PASSES,
    CaseScan,
    LabelClashError,
    ScanResult,
    ScanSetup,
    base_runs,
    check_label,
    pending_sources,
    print_scans,
    scan_project,
    succeeded_runs,
)
from muninn.cli.bench_vulnerabilities import (  # noqa: E402
    ScoredVulnerabilities,
    print_vulnerability_history,
    print_vulnerability_lists,
    print_vulnerability_misses,
    print_vulnerability_repeats,
    print_vulnerability_scores,
    print_vulnerability_totals,
    ratio_text,
    seconds_text,
)
from muninn.cli.common import (  # noqa: E402
    RepeatOption,
    cost_text,
    fail,
    local_time,
    model_provider,
    refuse_question_note,
    total_cost,
)
from muninn.cli.flow_changes import echo_flow_changes  # noqa: E402
from muninn.cli.history_table import print_history  # noqa: E402
from muninn.cli.project import ProjectCreateError, create_project  # noqa: E402
from muninn.cli.run import INTERRUPTED_EXIT_CODE  # noqa: E402
from muninn.core.errors import (  # noqa: E402
    FlowLoadError,
    ModelUnavailableError,
    RunNotFoundError,
    ToolUnavailableError,
)
from muninn.core.flow import Flow, load_flow, resolve_flow  # noqa: E402
from muninn.core.models import Billing  # noqa: E402
from muninn.core.ports import RunStore  # noqa: E402

bench_app = typer.Typer(name="bench", help="Score runs against the answers.", no_args_is_help=True)

DEFAULT_DATA_ROOT = CHECKOUT / "benchmarks"
DEFAULT_SCAN_FLOW = "detect"
SET_HELP = f"Answer set: {' or '.join(ANSWER_SETS)}."
DATA_ROOT_HELP = (
    "Folder that holds <set>/answers/*.json, <set>/vulnerabilities/*.json, "
    "and <set>/authorization/*.json."
)

SetOption = Annotated[str, typer.Option("--set", help=SET_HELP)]
DataRootOption = Annotated[Path, typer.Option(help=DATA_ROOT_HELP, file_okay=False)]


type AnyCase = Case | VulnerabilityCase | AuthorizationCase


class AnswerCases(NamedTuple):
    auth: list[Case]
    vulnerability: list[VulnerabilityCase]
    authorization: list[AuthorizationCase]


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
    cases = _cases(data_root, answer_set)
    if label is not None:
        _run_labeled(store, history, answer_set, cases.vulnerability, label, run_id)
        return
    auth_picked, vulnerability_picked, authorization_picked, notes = _picked_runs(
        store, cases, run_id
    )
    scored = _score_auth(history, answer_set, auth_picked)
    vulnerability_scored = _score_vulnerabilities(store, history, answer_set, vulnerability_picked)
    authorization_scored = _score_authorization(history, answer_set, authorization_picked)
    for note in notes:
        typer.echo(note, err=True)
    if not scored and not vulnerability_scored and not authorization_scored:
        fail(f"no run to score in the {answer_set} set")
    if scored:
        _print_scores(scored)
    if vulnerability_scored:
        print_vulnerability_scores(vulnerability_scored)
        print_vulnerability_totals(vulnerability_scored)
        print_vulnerability_lists(vulnerability_scored)
    if authorization_scored:
        print_authorization_scores(authorization_scored)
    _warn_of_other_sources(scored, authorization_scored)
    if answer_set == "dev":
        _print_misses([entry.score for entry in scored])
        print_vulnerability_misses(vulnerability_scored)
        print_authorization_misses(authorization_scored)


def _warn_of_other_sources(
    scored: list[Scored], authorization_scored: list[ScoredAuthorization]
) -> None:
    for entry in scored:
        if not entry.snapshot_matches:
            typer.echo(
                f"Warning: run {entry.run_id} was made from a source that is not the one "
                f"the {entry.score.case_id} answers pin.",
                err=True,
            )
    for authorization_entry in authorization_scored:
        if not authorization_entry.snapshot_matches:
            typer.echo(
                f"Warning: run {authorization_entry.run_id} was made from a source that is not "
                f"the one the {authorization_entry.score.case_id} authorization answers pin.",
                err=True,
            )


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
    print_vulnerability_lists(scored)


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


def _score_authorization(
    history: ScoreHistory,
    answer_set: str,
    picked: list[tuple[AuthorizationCase, ScorableControlsRun]],
) -> list[ScoredAuthorization]:
    scored: list[ScoredAuthorization] = []
    for case, found in picked:
        score = score_endpoint_controls(case, found.result)
        matches = found.run.source_snapshot == case.snapshot
        history.save_authorization(
            found.run.id, answer_set, case.id, score.counts, snapshot_matches=matches
        )
        scored.append(ScoredAuthorization(found.run.id, found.run.flow_name, score, matches))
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
    authorization_records = scores.list_authorization_scores(answer_set, case_id)
    run_ids |= {record.run_id for record in authorization_records}
    touched = {run_id for run_id in run_ids if human_nodes(store, run_id)}
    shown = [record for record in records if record.run_id not in touched]
    vulnerability_shown = [
        record for record in vulnerability_records if record.run_id not in touched
    ]
    authorization_shown = [
        record for record in authorization_records if record.run_id not in touched
    ]
    if not shown and not vulnerability_shown and not authorization_shown:
        typer.echo("No scores.")
    if shown:
        _print_history(shown)
    if vulnerability_shown:
        print_vulnerability_history(vulnerability_shown)
    if authorization_shown:
        print_authorization_history(authorization_shown)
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
    repeat: RepeatOption = None,
    data_root: DataRootOption = DEFAULT_DATA_ROOT,
) -> None:
    _require_text("--label", label)
    if runs is not None and label is None:
        fail("--runs needs --label, so that the runs to count are the ones with that label")
    if runs is not None and again:
        fail("--again and --runs cannot be used together; --runs already says how many runs")
    chosen = _chosen_cases(data_root, answer_set, cases)
    try:
        loaded = load_flow(resolve_flow(flow), repeat=repeat, tools_dir=user_tools_dir())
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
        check_label(setup)
        scans = _scan_passes(
            chosen, target, lambda case, number: _scan_case(setup, case, answer_set, number)
        )
    except (LabelClashError, ModelUnavailableError, ToolUnavailableError) as error:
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
    repeat: RepeatOption = None,
    data_root: DataRootOption = DEFAULT_DATA_ROOT,
) -> None:
    _require_text("--label", label)
    _require_text("--as", new_label)
    if new_label == label:
        fail("--as must differ from --label, so that the new runs can be told from the old ones")
    chosen = _chosen_cases(data_root, answer_set, cases)
    loaded = _flow_with_node(flow, from_node, repeat)
    setup = ScanSetup(
        store=LocalRunStore(muninn_home()),
        provider=model_provider(ctx),
        flow=loaded,
        again=False,
        label=new_label,
        base=label,
        rerun_from=from_node,
    )
    try:
        check_label(setup)
    except LabelClashError as error:
        fail(str(error))
    skipped, runnable = _rerunnable(setup, chosen)
    wanted = {case.id: len(base_runs(setup, case.id)) for case in runnable}
    sources = [run for case in runnable for run in pending_sources(setup, case.id)]
    if sources:
        echo_flow_changes(setup.store, sources, loaded, from_node)

    def rerun_case(case: AnyCase, number: int) -> list[CaseScan]:
        if number > wanted[case.id]:
            return []
        return scan_project(setup, setup.store.get_project(case.id), number)

    try:
        scans = _scan_passes(runnable, max(wanted.values(), default=0), rerun_case)
    except (LabelClashError, ModelUnavailableError, ToolUnavailableError) as error:
        fail(str(error))
    print_scans([*skipped, *scans], succeeded_runs(setup, list(wanted)), wanted)
    if any(entry.result is ScanResult.INTERRUPTED for entry in scans):
        raise typer.Exit(INTERRUPTED_EXIT_CODE)
    if any(entry.result not in PASSES for entry in scans):
        raise typer.Exit(1)


def _flow_with_node(flow: str, node: str, repeat: int | None) -> Flow:
    try:
        loaded = load_flow(resolve_flow(flow), repeat=repeat, tools_dir=user_tools_dir())
    except FlowLoadError as error:
        fail(str(error))
    ids = [each.id for each in loaded.nodes]
    if node not in ids:
        fail(f"flow {loaded.name!r} has no node {node!r}; nodes: {', '.join(ids)}")
    return loaded


def _rerunnable(setup: ScanSetup, chosen: list[AnyCase]) -> tuple[list[CaseScan], list[AnyCase]]:
    projects = {project.name for project in setup.store.list_projects()}
    skipped: list[CaseScan] = []
    runnable: list[AnyCase] = []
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
    chosen: list[AnyCase],
    target: int,
    scan_case: Callable[[AnyCase, int], list[CaseScan]],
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


def _scan_case(setup: ScanSetup, case: AnyCase, answer_set: str, target: int) -> list[CaseScan]:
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
    refuse_question_note(option, value)


def _chosen_cases(data_root: Path, answer_set: str, cases: list[str] | None) -> list[AnyCase]:
    by_kind = _cases(data_root, answer_set)
    chosen: list[AnyCase] = []
    for group in (by_kind.auth, by_kind.vulnerability, by_kind.authorization):
        taken = {case.id for case in chosen}
        chosen.extend(case for case in group if case.id not in taken)
    if cases:
        unknown = sorted(set(cases) - {case.id for case in chosen})
        if unknown:
            fail(f"no such case in the {answer_set} set: {', '.join(unknown)}")
        chosen = [case for case in chosen if case.id in cases]
    return chosen


def _fetch_case(case: AnyCase) -> FetchedSource:
    if isinstance(case, VulnerabilityCase):
        return fetch_vulnerability_source(case, muninn_home())
    return fetch_source(case, muninn_home())


def _cases(data_root: Path, answer_set: str) -> AnswerCases:
    try:
        cases = AnswerCases(
            load_cases(data_root, answer_set),
            load_vulnerability_cases(data_root, answer_set),
            load_authorization_cases(data_root, answer_set),
        )
    except AnswerFormatError as error:
        fail(str(error))
    if not any(cases):
        fail(
            f"no answers in {answers_dir(data_root, answer_set)}, "
            f"{vulnerabilities_dir(data_root, answer_set)}, "
            f"or {authorization_dir(data_root, answer_set)}"
        )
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


def _latest_controls_runs(
    store: RunStore, cases: list[AuthorizationCase]
) -> tuple[list[tuple[AuthorizationCase, ScorableControlsRun]], list[str]]:
    picked: list[tuple[AuthorizationCase, ScorableControlsRun]] = []
    notes: list[str] = []
    for case in cases:
        found, skipped = latest_scorable_controls_run(store, case)
        notes.extend(f"Authorization case {case.id}: skipped. {skip.reason}" for skip in skipped)
        if found is None:
            notes.append(f"Authorization case {case.id}: no run to score (project {case.id!r}).")
        else:
            picked.append((case, found))
    return picked, notes


def _picked_runs(
    store: RunStore, cases: AnswerCases, run_id: str | None
) -> tuple[
    list[tuple[Case, ScorableRun]],
    list[tuple[VulnerabilityCase, ScorableFindingsRun]],
    list[tuple[AuthorizationCase, ScorableControlsRun]],
    list[str],
]:
    if run_id is not None:
        return _requested_run(store, cases, run_id)
    auth_picked, notes = _latest_runs(store, cases.auth)
    vulnerability_picked, vulnerability_notes = _latest_findings_runs(store, cases.vulnerability)
    authorization_picked, authorization_notes = _latest_controls_runs(store, cases.authorization)
    return (
        auth_picked,
        vulnerability_picked,
        authorization_picked,
        [*notes, *vulnerability_notes, *authorization_notes],
    )


def _requested_run(
    store: RunStore, cases: AnswerCases, run_id: str
) -> tuple[
    list[tuple[Case, ScorableRun]],
    list[tuple[VulnerabilityCase, ScorableFindingsRun]],
    list[tuple[AuthorizationCase, ScorableControlsRun]],
    list[str],
]:
    try:
        run = store.get_run(run_id)
    except RunNotFoundError as error:
        fail(str(error))
    auth_matching = [case for case in cases.auth if case.id == run.project]
    vulnerability_matching = [case for case in cases.vulnerability if case.id == run.project]
    authorization_matching = [case for case in cases.authorization if case.id == run.project]
    if not auth_matching and not vulnerability_matching and not authorization_matching:
        known = ", ".join(sorted({case.id for kind in cases for case in kind}))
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
    authorization_picked: list[tuple[AuthorizationCase, ScorableControlsRun]] = []
    try:
        authorization_picked = [
            (case, check_scorable_controls(store, run)) for case in authorization_matching
        ]
    except RunNotScorableError as error:
        reasons.append(str(error))
    if not auth_picked and not vulnerability_picked and not authorization_picked:
        fail("; ".join(dict.fromkeys(reasons)))
    return auth_picked, vulnerability_picked, authorization_picked, list(dict.fromkeys(reasons))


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
    headers = [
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
    ]
    rows: list[list[str]] = []
    previous: dict[tuple[str, str], float | None] = {}
    for record in records:
        facts = record.run
        recall = record.counts.recall
        before = previous.get((record.set_name, record.case_id))
        previous[(record.set_name, record.case_id)] = recall
        rows.append(
            [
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
            ]
        )
    print_history(Console(), "Authentication", headers, rows, ("Case", "Recall", "Precision"))


def _recall(counts: Counts) -> str:
    return ratio_text(counts.public_caught, counts.public_total)


def _precision(counts: Counts) -> str:
    return ratio_text(counts.public_caught, counts.public_caught + counts.false_public)
