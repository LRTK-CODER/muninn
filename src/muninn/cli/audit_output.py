import shutil
import stat
import tempfile
from pathlib import Path

import typer

from muninn.adapters.run_store import LocalRunStore
from muninn.cli.common import fail, visible
from muninn.cli.flow_changes import stored_flow
from muninn.core.flow import AuditNode
from muninn.core.models import NodeRun, NodeStatus, Run
from muninn.core.results import AuditOutput, Findings, parse_result

REPORT_FILE = "REPORT.md"
MAX_REPORT_CHARACTERS = 100_000
STAGING_PREFIX = ".muninn-export-"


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
        with report.open(encoding="utf-8", errors="replace") as stream:
            text = stream.read(MAX_REPORT_CHARACTERS + 1)
        typer.echo(visible(text[:MAX_REPORT_CHARACTERS]).rstrip("\n"))
        if len(text) > MAX_REPORT_CHARACTERS:
            typer.echo(
                f"\nReport cut: it is {report.stat().st_size} bytes and only the first "
                f"{MAX_REPORT_CHARACTERS:,} characters are shown. To get all of it: "
                f"muninn run export {run.id} --format audit --out <folder>"
            )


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
    if len(nodes) > 1:
        names = ", ".join(node.node_id for node in nodes)
        fail(
            f"run {run.id} has {len(nodes)} audit nodes ({names}); this version exports a run "
            "with one audit node"
        )
    [node] = nodes
    folder = store.node_output(run.id, node.node_id)
    if node.status is not NodeStatus.SUCCEEDED:
        kept = (
            "it has no output folder"
            if folder is None
            else f"its output folder is kept in the run record at {folder}"
        )
        fail(
            f"audit node {node.node_id} of run {run.id} is {node.status}, not succeeded, so "
            f"there is no finished audit to export; {kept}"
        )
    if folder is None:
        fail(f"audit node {node.node_id} of run {run.id} has no output folder")
    try:
        files, irregular = _scan(folder)
    except OSError as error:
        fail(f"cannot read the output folder {folder}: {error}")
    if irregular is not None:
        entry = irregular.relative_to(folder)
        fail(
            visible(
                f"the output folder holds {entry}, which is not a regular file or folder; "
                "nothing was copied"
            )
        )
    if destination.is_symlink() or (destination.exists() and not _is_empty_folder(destination)):
        fail(f"{destination} exists and is not an empty folder; export never overwrites or merges")
    if _is_inside(destination, folder):
        fail(f"{destination} is inside the output folder it would copy")
    _publish(folder, destination)
    noun = "file" if files == 1 else "files"
    typer.echo(visible(f"Exported {files} {noun} to {destination}"))


def _publish(folder: Path, destination: Path) -> None:
    staged: Path | None = None
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        staged = Path(tempfile.mkdtemp(dir=destination.parent, prefix=STAGING_PREFIX))
        shutil.copytree(folder, staged, symlinks=True, dirs_exist_ok=True)
        # rename(2) replaces an empty folder and fails on a folder that has files, so of two
        # exports to one destination exactly one is published whole.
        staged.rename(destination)
    except OSError as error:
        left = "nothing was left behind"
        if staged is not None:
            shutil.rmtree(staged, ignore_errors=True)
            if staged.exists():
                left = f"some files could not be removed from {staged}"
        if destination.is_symlink() or (destination.exists() and not _is_empty_folder(destination)):
            fail(
                f"{destination} exists and is not an empty folder; export never overwrites or "
                f"merges; {left}"
            )
        fail(f"cannot copy the output folder to {destination}: {error}; {left}")


def _scan(folder: Path) -> tuple[int, Path | None]:
    """The number of regular files under the folder, and the first entry that is neither a
    regular file nor a folder, a symbolic link included."""
    files = 0
    pending = [folder]
    while pending:
        for entry in sorted(pending.pop().iterdir()):
            mode = entry.lstat().st_mode
            if stat.S_ISDIR(mode):
                pending.append(entry)
            elif stat.S_ISREG(mode):
                files += 1
            else:
                return files, entry
    return files, None


def _is_inside(destination: Path, folder: Path) -> bool:
    resolved = destination.resolve()
    for ancestor in (resolved, *resolved.parents):
        try:
            if ancestor.samefile(folder):
                return True
        except OSError:
            continue
    return False


def _is_empty_folder(path: Path) -> bool:
    return path.is_dir() and not any(path.iterdir())
