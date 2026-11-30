import json
from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.table import Table

from muninn.adapters.agent_engine import LangChainAgentEngine
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.docker_runner import DockerToolRunner
from muninn.adapters.node_scripts import NodeSkillScripts
from muninn.adapters.paths import muninn_home, user_tools_dir
from muninn.adapters.prices import load_prices
from muninn.adapters.run_store import LocalRunStore
from muninn.adapters.spend_book import LocalSpendBook
from muninn.cli.audit_output import (
    audit_without_findings,
    export_output_folder,
    kept_audit,
    print_coverage_critics,
    print_hunting_limits,
    print_incomplete,
    print_model_retries,
    print_open_work,
    print_reports,
)
from muninn.cli.common import (
    BudgetOption,
    HuntingMinutesOption,
    RepeatOption,
    cost_text,
    fail,
    local_time,
    model_provider,
    refuse_chat_note,
    run_cost_text,
    run_status_text,
    visible,
)
from muninn.cli.flow_changes import echo_flow_changes
from muninn.cli.history_table import print_history
from muninn.cli.progress import RunProgress
from muninn.core.errors import (
    FlowLoadError,
    ModelUnavailableError,
    ProjectNotFoundError,
    RunNotFoundError,
    RunNotResumableError,
    ToolUnavailableError,
)
from muninn.core.flow import load_flow, resolve_flow
from muninn.core.models import NodeRun, Run, RunStatus, SubagentRun
from muninn.core.pricing import Price
from muninn.core.results import Finding, FindingReports, Findings, NodeResult
from muninn.core.sarif import sarif_log
from muninn.flow.ports import ModelProvider, RunEvent, RunObserver, ignore_events
from muninn.flow.runner import Engine

run_app = typer.Typer(name="run", help="Start, resume, and inspect runs.", no_args_is_help=True)
node_app = typer.Typer(name="node", help="Inspect the nodes of a run.", no_args_is_help=True)

INTERRUPTED_EXIT_CODE = 130
FAIL_ON_EXIT_CODE = 3


class ExportFormat(StrEnum):
    SARIF = "sarif"
    AUDIT = "audit"


class FailOn(StrEnum):
    FINDINGS = "findings"
    ALL = "all"


@run_app.command("start")
def start(  # noqa: PLR0913
    ctx: typer.Context,
    project: Annotated[str, typer.Argument(help="Project name.")],
    flow: Annotated[str, typer.Option(help="Flow file, or the name of a bundled flow.")],
    repeat: RepeatOption = None,
    hunting_minutes: HuntingMinutesOption = None,
    budget: BudgetOption = None,
) -> None:
    store = LocalRunStore(muninn_home())
    try:
        found = store.get_project(project)
    except ProjectNotFoundError as error:
        fail(str(error))
    try:
        loaded = load_flow(
            resolve_flow(flow),
            repeat=repeat,
            tools_dir=user_tools_dir(),
            hunting_minutes=hunting_minutes,
        )
    except FlowLoadError as error:
        fail(str(error))
    with open_engine(store, model_provider(ctx), budget) as engine:
        try:
            run = engine.start(found, loaded)
        except (
            FlowLoadError,
            RunNotResumableError,
            ModelUnavailableError,
            ToolUnavailableError,
        ) as error:
            fail(str(error))
    _finish(store, run)


@run_app.command("resume")
def resume(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(metavar="RUN")],
    budget: BudgetOption = None,
) -> None:
    store = LocalRunStore(muninn_home())
    with open_engine(store, model_provider(ctx), budget) as engine:
        try:
            run = engine.resume(run_id)
        except (
            FlowLoadError,
            RunNotFoundError,
            RunNotResumableError,
            ModelUnavailableError,
            ToolUnavailableError,
        ) as error:
            fail(str(error))
    _finish(store, run)


@run_app.command("rerun")
def rerun(  # noqa: PLR0913
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(metavar="RUN")],
    from_node: Annotated[
        str, typer.Option("--from", metavar="NODE", help="Node to start again from.")
    ],
    flow: Annotated[
        str | None,
        typer.Option(
            help="Flow file, or the name of a bundled flow. Defaults to the bundled flow "
            "with the name the run used."
        ),
    ] = None,
    label: Annotated[
        str | None, typer.Option(help="Note for the new run, instead of the default one.")
    ] = None,
    repeat: RepeatOption = None,
    hunting_minutes: HuntingMinutesOption = None,
    budget: BudgetOption = None,
) -> None:
    refuse_chat_note("--label", label)
    store = LocalRunStore(muninn_home())
    try:
        source = store.get_run(run_id)
        loaded = load_flow(
            resolve_flow(flow or source.flow_name),
            repeat=repeat,
            tools_dir=user_tools_dir(),
            hunting_minutes=hunting_minutes,
            from_node=from_node,
        )
    except (RunNotFoundError, FlowLoadError) as error:
        fail(str(error))
    typer.echo(f"Rerunning run {source.id} from node {from_node}.", err=True)
    echo_flow_changes(store, [source], loaded, from_node)
    with open_engine(store, model_provider(ctx), budget) as engine:
        try:
            run = engine.rerun(source.id, loaded, from_node, label)
        except (
            FlowLoadError,
            RunNotResumableError,
            ModelUnavailableError,
            ToolUnavailableError,
        ) as error:
            fail(str(error))
    _finish(store, run)


@run_app.command("list")
def list_runs(
    project: Annotated[str | None, typer.Argument(help="Only runs of this project.")] = None,
) -> None:
    store = LocalRunStore(muninn_home())
    runs = store.list_runs(project)
    if not runs:
        typer.echo("No runs.")
        return
    table = Table("Run", "Project", "Flow", "Status", "Started")
    table.columns[0].overflow = "fold"
    for run in runs:
        table.add_row(
            run.id,
            run.project,
            run.flow_name,
            run_status_text(store, run),
            local_time(run.started_at),
        )
    Console().print(table)


@run_app.command("show")
def show(run_id: Annotated[str, typer.Argument(metavar="RUN")]) -> None:
    store = LocalRunStore(muninn_home())
    try:
        run = store.get_run(run_id)
    except RunNotFoundError as error:
        fail(str(error))
    print_incomplete(store, run)
    _print_run(store, run)
    print_reports(store, run)


@run_app.command("export")
def export(
    run_id: Annotated[str, typer.Argument(metavar="RUN")],
    export_format: Annotated[ExportFormat, typer.Option("--format", help="File format to write.")],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "--out",
            help="File to write for sarif, which defaults to standard output. "
            "For audit, the folder to copy the audit node's output folder to: it must not exist "
            "or be empty.",
        ),
    ] = None,
    fail_on: Annotated[
        FailOn | None,
        typer.Option(
            help="After writing the log, exit with code 3 if this list has an entry: "
            "findings (the Findings list) or all (Findings and Hardening)."
        ),
    ] = None,
) -> None:
    if export_format is ExportFormat.AUDIT:
        if fail_on is not None:
            raise typer.BadParameter(
                "an audit has no findings list to fail on", param_hint="--fail-on"
            )
        if output is None:
            raise typer.BadParameter("--format audit needs a folder", param_hint="--out")
    store = LocalRunStore(muninn_home())
    try:
        run = store.get_run(run_id)
    except RunNotFoundError as error:
        fail(str(error))
    if export_format is ExportFormat.AUDIT and output is not None:
        export_output_folder(store, run, output)
        return
    nodes = store.list_node_runs(run.id)
    found = _last_result(store, run.id, nodes, Findings)
    if found is None:
        if audit_without_findings(store, run):
            fail(
                f"run {run.id} has an audit node and no findings list, so there is nothing to "
                "write as SARIF; use --format audit --out <folder> to export the audit output"
            )
        fail(f"run {run.id} has no findings result to export")
    reports = _last_result(store, run.id, nodes, FindingReports)
    text = json.dumps(sarif_log(found, reports, version("muninn")), indent=2)
    if output is None:
        typer.echo(text)
    else:
        output.write_text(text + "\n", encoding="utf-8")
    findings = sum(not entry.is_hardening for entry in found.findings)
    hardening = len(found.findings) - findings
    if fail_on is not None and (findings or (fail_on is FailOn.ALL and hardening)):
        finding_noun = "finding" if findings == 1 else "findings"
        hardening_noun = "hardening entry" if hardening == 1 else "hardening entries"
        typer.echo(
            f"{findings} {finding_noun} and {hardening} {hardening_noun}: "
            f"failing because of --fail-on {fail_on}",
            err=True,
        )
        raise typer.Exit(FAIL_ON_EXIT_CODE)


@node_app.command("show")
def show_node(
    run_id: Annotated[str, typer.Argument(metavar="RUN")],
    node_id: Annotated[str, typer.Argument(metavar="NODE")],
    subagent: Annotated[
        int | None,
        typer.Option(
            "--subagent",
            metavar="N",
            help="Print sub-agent N of an audit node and its conversation instead.",
        ),
    ] = None,
) -> None:
    store = LocalRunStore(muninn_home())
    try:
        store.get_run(run_id)
    except RunNotFoundError as error:
        fail(str(error))
    nodes = {node.node_id: node for node in store.list_node_runs(run_id)}
    if node_id not in nodes:
        fail(f"run {run_id} has no node {node_id!r}; nodes: {', '.join(nodes)}")
    node = nodes[node_id]
    if subagent is not None:
        _show_subagent(store, run_id, node_id, subagent)
        return
    typer.echo(f"Node {node.node_id} of run {run_id}: {node.status} ({_describe(node)})")
    if node.error:
        typer.echo(visible(f"Error: {node.error}"))
    result = store.read_node_result(run_id, node_id)
    typer.echo("\nResult:")
    typer.echo("(none)" if result is None else json.dumps(result, indent=2))
    issues = store.read_node_issues(run_id, node_id)
    if issues:
        typer.echo("\nIssues left after review:")
        for issue in issues:
            typer.echo(visible(f"- {issue['where']}: {issue['message']}"))
    if node.kind == "tool":
        execution = store.read_node_exec(run_id, node_id)
        typer.echo("\nExecution:")
        typer.echo("(none)" if execution is None else json.dumps(execution, indent=2))
        typer.echo("\nStderr:")
        typer.echo(visible(store.read_node_stderr(run_id, node_id) or "(none)"))
        return
    typer.echo("\nConversation:")
    for message in store.read_messages(run_id, node_id):
        typer.echo(_format_message(message))
    if node.kind == "audit":
        _print_subagents(store, run_id, node_id)


def _show_subagent(store: LocalRunStore, run_id: str, node_id: str, number: int) -> None:
    records = {record.number: record for record in store.list_subagents(run_id, node_id)}
    if number not in records:
        known = ", ".join(str(n) for n in records) or "none"
        fail(f"node {node_id} of run {run_id} has no sub-agent {number}; sub-agents: {known}")
    record = records[number]
    typer.echo(
        f"Sub-agent {number} of node {node_id} of run {run_id}: {record.status} "
        f"({record.role}, {record.model}, {record.billing}, {_span(record)}, tokens "
        f"{record.input_tokens}/{record.output_tokens}, {cost_text(record.cost_usd, [])}, "
        f"{record.model_calls} model calls, {record.tool_calls} tool calls)"
    )
    if record.agent_id is not None:
        typer.echo(visible(f"Agent ID: {record.agent_id}"))
    if record.model_retries:
        typer.echo(f"Model retries: {record.model_retries}")
    if record.send_backs:
        typer.echo(f"Reply send-backs: {record.send_backs}")
    if record.error:
        typer.echo(visible(f"Error: {record.error}"))
    typer.echo("\nConversation:")
    for message in store.read_subagent_messages(run_id, node_id, number):
        typer.echo(_format_message(message))


def _print_subagents(store: LocalRunStore, run_id: str, node_id: str) -> None:
    records = store.list_subagents(run_id, node_id)
    if not records:
        return
    typer.echo("")
    print_history(
        Console(),
        f"Sub-agents of {node_id}",
        ("Sub-agent", "Role", "Status", "Time", "Tokens in/out", "Cost"),
        [
            (
                str(record.number),
                record.role,
                record.status,
                _span(record),
                f"{record.input_tokens}/{record.output_tokens}",
                cost_text(record.cost_usd, []),
            )
            for record in records
        ],
        keys=("Sub-agent", "Status"),
    )


@node_app.command("chat")
def chat_node(  # noqa: PLR0913
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(metavar="RUN")],
    node_id: Annotated[str, typer.Argument(metavar="NODE")],
    message: Annotated[
        str, typer.Option("--message", help="What to ask or tell the node, in its own session.")
    ],
    *,
    update: Annotated[
        bool,
        typer.Option(
            "--update",
            help="Ask the node for its result again after its answer, and run the nodes after "
            "it again with that result.",
        ),
    ] = False,
    budget: BudgetOption = None,
) -> None:
    """Ask a finished agent node a question, or tell it something. The answer goes to standard
    output.

    This makes a new run that copies the old one and adds the exchange to the node's
    conversation. The old run does not change. Without --update no other node runs again.
    """
    store = LocalRunStore(muninn_home())
    with open_engine(store, model_provider(ctx), budget) as engine:
        try:
            answered = engine.chat(run_id, node_id, message, update=update)
        except (
            RunNotFoundError,
            RunNotResumableError,
            FlowLoadError,
            ModelUnavailableError,
            ToolUnavailableError,
        ) as error:
            fail(str(error))
    run = answered.run
    typer.echo(f"New run {run.id}: {run.note}", err=True)
    if answered.text is not None:
        typer.echo(visible(answered.text))
    if run.status is RunStatus.SUCCEEDED and answered.text is not None:
        return
    typer.echo(visible(f"Run {run.id}: {run.status}. {run.stop_reason}"), err=True)
    raise typer.Exit(1 if run.status is RunStatus.FAILED else INTERRUPTED_EXIT_CODE)


@contextmanager
def open_engine(
    store: LocalRunStore,
    provider: ModelProvider,
    budget: float | None = None,
    watch: RunObserver = ignore_events,
) -> Iterator[Engine]:
    prices = _prices()
    with open_checkpointer(muninn_home()) as saver, _progress() as progress:

        def observe(event: RunEvent) -> None:
            progress(event)
            watch(event)

        yield Engine(
            store,
            provider,
            saver,
            observer=observe,
            tool_runner=DockerToolRunner(on_pull=_announce_pull),
            prices=prices,
            budget=budget,
            spend_book=LocalSpendBook(muninn_home()),
            agent_engine=LangChainAgentEngine(),
            skill_scripts=NodeSkillScripts,
        )


def _announce_pull(image: str) -> None:
    typer.echo(f"Pulling image {image}", err=True)


def _prices() -> dict[str, Price]:
    return load_prices(muninn_home(), lambda message: typer.echo(f"warning: {message}", err=True))


def _progress() -> RunProgress:
    return RunProgress(Console(stderr=True))


def _finish(store: LocalRunStore, run: Run) -> None:
    _print_run(store, run)
    if run.status not in (RunStatus.FAILED, RunStatus.STOPPED):
        return
    if kept_audit(store, run):
        typer.echo(
            "\nThe audit kept its result as incomplete, and a resume would erase it. "
            "Start a new run for a full audit.",
            err=True,
        )
    else:
        typer.echo(f"\nResume with: muninn run resume {run.id}", err=True)
    raise typer.Exit(1 if run.status is RunStatus.FAILED else INTERRUPTED_EXIT_CODE)


def _print_run(store: LocalRunStore, run: Run) -> None:
    nodes = store.list_node_runs(run.id)
    typer.echo(f"Run {run.id}: {run_status_text(store, run)}")
    typer.echo(f"Project {run.project}, flow {run.flow_name}, started {local_time(run.started_at)}")
    if run.stop_reason:
        typer.echo(visible(f"Stopped because: {run.stop_reason}"))
    table = Table("Node", "Status", "Time", "Tokens in/out", "Cost", "Tool calls", "Issues")
    for node in nodes:
        table.add_row(
            _name(node),
            node.status,
            _duration(node),
            f"{node.input_tokens}/{node.output_tokens}",
            cost_text(node.cost_usd, []),
            str(node.tool_calls),
            str(len(store.read_node_issues(run.id, node.node_id))),
        )
    Console().print(table)
    typer.echo(
        f"Total tokens in/out: {sum(n.input_tokens for n in nodes)}/"
        f"{sum(n.output_tokens for n in nodes)}. "
        f"Cost: {run_cost_text(store, run.id)}."
    )
    for node in nodes:
        if node.kind == "audit":
            _print_subagents(store, run.id, node.node_id)
    print_open_work(store, run)
    print_model_retries(store, run)
    print_coverage_critics(store, run)
    print_hunting_limits(store, run)
    found = _last_result(store, run.id, nodes, Findings)
    if found is not None:
        _print_findings(found)


def _last_result[T: NodeResult](
    store: LocalRunStore, run_id: str, nodes: list[NodeRun], schema: type[T]
) -> T | None:
    for node in reversed(nodes):
        saved = store.read_node_result(run_id, node.node_id)
        if saved is not None and saved.get("schema") == schema.schema_id():
            return schema.from_json(saved)
    return None


def _print_findings(found: Findings) -> None:
    numbered = list(enumerate(found.findings, 1))
    _print_numbered("Findings", [(n, f) for n, f in numbered if not f.is_hardening])
    _print_numbered("Hardening", [(n, f) for n, f in numbered if f.is_hardening])


def _print_numbered(heading: str, entries: list[tuple[int, Finding]]) -> None:
    typer.echo(f"\n{heading}: {len(entries)}")
    for number, finding in entries:
        typer.echo(f"{number}. {finding.title} (CWE-{finding.cwe}, {finding.kind})")
        where = f"{finding.location.file}:{finding.location.line}"
        if finding.endpoint is not None:
            where += f"  {finding.endpoint.method} {finding.endpoint.path}"
        typer.echo(f"   {where}")
        typer.echo(f"   {finding.reason}")


def _name(node: NodeRun) -> str:
    return node.node_id if node.kind == "agent" else f"{node.node_id} ({node.kind})"


def _describe(node: NodeRun) -> str:
    if node.kind == "tool":
        return f"tool, {_duration(node)}"
    return (
        f"{node.model}, {node.billing}, {_duration(node)}, tokens "
        f"{node.input_tokens}/{node.output_tokens}, "
        f"{cost_text(node.cost_usd, [])}, {node.tool_calls} tool calls"
    )


def _duration(node: NodeRun) -> str:
    if node.started_at is None or node.ended_at is None:
        return "-"
    return f"{(node.ended_at - node.started_at).total_seconds():.1f}s"


def _span(record: SubagentRun) -> str:
    if record.finished_at is None:
        return "-"
    return f"{(record.finished_at - record.started_at).total_seconds():.1f}s"


def _format_message(message: dict[str, Any]) -> str:
    lines = [visible(f"[{message['role']}] {message['content']}").rstrip()]
    for call in message.get("tool_calls", []):
        lines.append(f"  call {visible(call['name'])}({json.dumps(call['args'])})")
    if (declined := message.get("declined")) is not None:
        category = f" (category {declined['category']})" if declined.get("category") else ""
        explanation = f": {declined['explanation']}" if declined.get("explanation") else ""
        lines.append(visible(f"  declined{category}{explanation}"))
    return "\n".join(lines)
