import shutil
from pathlib import Path

import typer

from muninn.adapters.run_store import LocalRunStore
from muninn.cli.common import fail, visible
from muninn.cli.flow_changes import stored_flow
from muninn.core.flow import AuditNode
from muninn.core.models import NodeRun, NodeStatus, Run
from muninn.core.results import AuditOutput, Findings, parse_result

REPORT_FILE = "REPORT.md"


def _audit_nodes(store: LocalRunStore, run: Run) -> list[NodeRun]:
    return [node for node in store.list_node_runs(run.id) if node.kind == "audit"]


def print_incomplete(store: LocalRunStore, run: Run) -> None:
    for node in _audit_nodes(store, run):
        saved = store.read_node_result(run.id, node.node_id)
        output = parse_result(saved) if node.status is NodeStatus.SUCCEEDED and saved else None
        if isinstance(output, AuditOutput) and output.run_status == "incomplete":
            reason = " ".join((output.incomplete_reason or "no reason given").split())
            typer.echo(visible(f"Audit node {node.node_id} ended incomplete: {reason}"))


def print_reports(store: LocalRunStore, run: Run) -> None:
    for node in _audit_nodes(store, run):
        if node.status is not NodeStatus.SUCCEEDED:
            continue
        folder = store.node_output(run.id, node.node_id)
        report = None if folder is None else folder / REPORT_FILE
        if report is None or report.is_symlink() or not report.is_file():
            typer.echo(f"\nAudit node {node.node_id} wrote no {REPORT_FILE}.")
            continue
        typer.echo(f"\nReport of audit node {node.node_id} ({REPORT_FILE}):\n")
        typer.echo(visible(report.read_text(encoding="utf-8", errors="replace")).rstrip("\n"))


def audit_without_findings(store: LocalRunStore, run: Run) -> bool:
    """Whether the flow the run used has an audit node and no node that gives findings."""
    flow = stored_flow(store, run)
    return (
        flow is not None
        and any(isinstance(node, AuditNode) for node in flow.nodes)
        and not any(node.result_name == Findings.name for node in flow.nodes)
    )


def export_output_folder(store: LocalRunStore, run: Run, destination: Path) -> None:
    nodes = _audit_nodes(store, run)
    if not nodes:
        fail(f"run {run.id} has no audit node, so there is no audit output to export")
    node = nodes[-1]
    folder = store.node_output(run.id, node.node_id)
    if folder is None:
        fail(f"audit node {node.node_id} of run {run.id} has no output folder")
    if destination.is_symlink() or (destination.exists() and not _is_empty_folder(destination)):
        fail(f"{destination} exists and is not an empty folder; export never overwrites or merges")
    if destination.resolve().is_relative_to(folder.resolve()):
        fail(f"{destination} is inside the output folder it would copy")
    created = not destination.exists()
    try:
        shutil.copytree(folder, destination, symlinks=True, dirs_exist_ok=True)
    except OSError as error:
        if created:
            shutil.rmtree(destination, ignore_errors=True)
        fail(f"cannot copy the output folder to {destination}: {error}")


def _is_empty_folder(path: Path) -> bool:
    return path.is_dir() and not any(path.iterdir())
