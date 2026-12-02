import fcntl
import os
import shutil
import stat
from pathlib import Path

import typer

from muninn.adapters.run_store import LocalRunStore
from muninn.cli.common import fail, visible
from muninn.cli.flow_changes import stored_flow
from muninn.core.audit import MISSING_UNITS, REPORT_FILE
from muninn.core.flow import AuditNode
from muninn.core.models import NodeRun, Run
from muninn.core.results import (
    AuditOutput,
    Findings,
    audit_output,
    has_audit_output,
    holds_kept_result,
    plural,
)

MISSING_NAMES = {MISSING_UNITS: "coverage unit"}
MAX_REPORT_CHARACTERS = 100_000


def _audit_nodes(store: LocalRunStore, run: Run) -> list[NodeRun]:
    return [node for node in store.list_node_runs(run.id) if node.kind == "audit"]


def kept_audit(store: LocalRunStore, run: Run) -> bool:
    """Whether an audit node of the run failed and kept its result."""
    return any(
        holds_kept_result(node.status, store.read_node_result(run.id, node.node_id))
        for node in _audit_nodes(store, run)
    )


def print_incomplete(store: LocalRunStore, run: Run) -> None:
    for node in _audit_nodes(store, run):
        saved = store.read_node_result(run.id, node.node_id)
        output = audit_output(node.status, saved)
        if isinstance(output, AuditOutput) and output.run_status == "incomplete":
            reason = " ".join((output.incomplete_reason or "no reason given").split())
            typer.echo(visible(f"Audit node {node.node_id} ended incomplete: {reason}"))
            if output.stopped_by is not None:
                typer.echo(visible(f"  stopped by: {output.stopped_by}"))


def print_open_work(store: LocalRunStore, run: Run) -> None:
    for node in _audit_nodes(store, run):
        saved = store.read_node_result(run.id, node.node_id)
        output = audit_output(node.status, saved)
        if not isinstance(output, AuditOutput) or output.open_work is None:
            continue
        work = output.open_work
        left = []
        if work.unfinished_units:
            left.append(f"{plural(work.unfinished_units, 'unit')} with no result")
        if work.unrecorded_fingerprints:
            left.append(f"{plural(work.unrecorded_fingerprints, 'fingerprint')} with no record")
        left += [f"no {MISSING_NAMES.get(name, name)}" for name in work.missing]
        if work.stale_report:
            left.append(f"a {REPORT_FILE} older than the records")
        end = f"at the end {', '.join(left)}" if left else "nothing open at the end"
        sent = plural(work.rounds, "work round")
        typer.echo(visible(f"Open work of audit node {node.node_id}: {sent} sent, {end}"))


def print_model_retries(store: LocalRunStore, run: Run) -> None:
    for node in _audit_nodes(store, run):
        saved = store.read_node_result(run.id, node.node_id)
        output = audit_output(node.status, saved)
        if isinstance(output, AuditOutput) and output.model_retries:
            typer.echo(
                visible(f"Model retries of audit node {node.node_id}: {output.model_retries}")
            )


def print_coverage_critics(store: LocalRunStore, run: Run) -> None:
    for node in _audit_nodes(store, run):
        saved = store.read_node_result(run.id, node.node_id)
        output = audit_output(node.status, saved)
        if isinstance(output, AuditOutput) and output.coverage_critic is not None:
            critic = output.coverage_critic
            declined = (
                f", {plural(len(critic.declined), 'gap')} declined as covered"
                if critic.declined
                else ""
            )
            typer.echo(
                visible(
                    f"Coverage critic of audit node {node.node_id}: "
                    f"{plural(critic.corrections, 'correction')} sent, "
                    f"last reply named {critic.named}{declined}"
                )
            )


def print_hunting_limits(store: LocalRunStore, run: Run) -> None:
    for node in _audit_nodes(store, run):
        saved = store.read_node_result(run.id, node.node_id)
        output = audit_output(node.status, saved)
        if isinstance(output, AuditOutput) and output.hunting is not None:
            limit = output.hunting
            typer.echo(
                visible(
                    f"Hunting time of audit node {node.node_id}: limit "
                    f"{plural_minutes(limit.minutes)}, "
                    f"{'reached' if limit.reached else 'not reached'}, "
                    f"{plural(limit.deferred_units, 'unit')} deferred, "
                    f"{plural(limit.refused_hunters, 'hunter')} refused"
                )
            )


def plural_minutes(minutes: float) -> str:
    return f"{minutes:g} minute{'' if minutes == 1 else 's'}"


def print_reports(store: LocalRunStore, run: Run) -> None:
    for node in _audit_nodes(store, run):
        if not has_audit_output(node.status, store.read_node_result(run.id, node.node_id)):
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
    if not has_audit_output(node.status, store.read_node_result(run.id, node.node_id)):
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
    try:
        created = _make_folder(destination)
        descriptor = os.open(destination, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        fail(f"cannot copy the output folder to {destination}: {error}; nothing was copied")
    try:
        _copy_under_lock(folder, destination, descriptor, created=created)
    finally:
        os.close(descriptor)


def _make_folder(destination: Path) -> bool:
    """Create the destination, and say whether this command was the one that created it."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        destination.mkdir()
    except FileExistsError:
        return False
    return True


def _copy_under_lock(folder: Path, destination: Path, descriptor: int, *, created: bool) -> None:
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fail(
            f"another export is writing to {destination}; export never overwrites or merges "
            "and nothing was copied"
        )
    except OSError as error:
        fail(f"cannot lock {destination}: {error}; nothing was copied")
    if not _is_empty_folder(destination):
        fail(f"{destination} exists and is not an empty folder; export never overwrites or merges")
    try:
        shutil.copytree(folder, destination, symlinks=True, dirs_exist_ok=True)
    except OSError as error:
        clean = _clear(destination, remove=created)
        left = (
            f"nothing was left in {destination}"
            if clean
            else f"some files could not be removed from {destination}"
        )
        fail(f"cannot copy the output folder to {destination}: {error}; {left}")


def _clear(destination: Path, *, remove: bool) -> bool:
    if remove:
        shutil.rmtree(destination, ignore_errors=True)
        return not destination.exists()
    try:
        for child in destination.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
        return not any(destination.iterdir())
    except OSError:
        return False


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
