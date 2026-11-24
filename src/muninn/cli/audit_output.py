import typer

from muninn.adapters.run_store import LocalRunStore
from muninn.cli.common import visible
from muninn.core.models import NodeRun, NodeStatus, Run
from muninn.core.results import AuditOutput, parse_result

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
