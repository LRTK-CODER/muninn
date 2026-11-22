import shutil
import sqlite3
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.paths import muninn_home
from muninn.adapters.run_store import LocalRunStore, ProjectRemoval
from muninn.adapters.source_snapshot import snapshot_source
from muninn.cli.common import fail, local_time, run_cost_text, run_status_text, visible
from muninn.cli.history_table import print_history
from muninn.core.errors import (
    InvalidIdentifierError,
    ProjectChangedError,
    ProjectExistsError,
    ProjectNotFoundError,
)
from muninn.core.models import Project, validate_identifier

project_app = typer.Typer(name="project", help="Manage projects.", no_args_is_help=True)


class ProjectCreateError(Exception):
    pass


def create_project(name: str, source: Path) -> Project:
    """Copy `source` into a new project; `source` must be a resolved directory."""
    home = muninn_home()
    if home.resolve().is_relative_to(source):
        raise ProjectCreateError(f"MUNINN_HOME {home} is inside the source {source}")
    store = LocalRunStore(home)
    try:
        validate_identifier(name, "project name")
    except InvalidIdentifierError as error:
        raise ProjectCreateError(str(error)) from error
    if any(existing.name == name for existing in store.list_projects()):
        raise ProjectCreateError(f"project {name!r} already exists")
    project_dir = store.project_dir(name)
    try:
        project_dir.mkdir(parents=True)
    except FileExistsError as error:
        raise ProjectCreateError(f"{project_dir} already exists") from error
    try:
        snapshot = snapshot_source(source, project_dir / "source")
    except OSError as error:
        shutil.rmtree(project_dir, ignore_errors=True)
        raise ProjectCreateError(f"could not copy {source}: {error}") from error
    project = Project(
        name=name, source=str(source), source_snapshot=snapshot, created_at=datetime.now(UTC)
    )
    try:
        store.add_project(project)
    except ProjectExistsError as error:
        raise ProjectCreateError(str(error)) from error
    return project


@project_app.command("create")
def create(
    name: Annotated[str, typer.Argument(help="Project name.")],
    source: Annotated[
        Path,
        typer.Option(
            help="Directory to analyze. It is copied into the project.",
            exists=True,
            file_okay=False,
            resolve_path=True,
        ),
    ],
) -> None:
    try:
        project = create_project(name, source)
    except ProjectCreateError as error:
        fail(str(error))
    typer.echo(f"Created project {name} ({project.source_snapshot})")


@project_app.command("list")
def list_projects() -> None:
    projects = LocalRunStore(muninn_home()).list_projects()
    if not projects:
        typer.echo("No projects.")
        return
    table = Table("Name", "Source", "Snapshot", "Created")
    table.columns[1].overflow = "fold"
    for project in projects:
        table.add_row(
            project.name,
            project.source,
            project.source_snapshot,
            local_time(project.created_at),
        )
    Console().print(table)


LATEST_RUNS = 5


@project_app.command("show")
def show(name: Annotated[str, typer.Argument(help="Project name.")]) -> None:
    store = LocalRunStore(muninn_home())
    try:
        project = store.get_project(name)
    except ProjectNotFoundError as error:
        fail(str(error))
    typer.echo(f"Project {project.name}")
    typer.echo(f"Source: {visible(project.source)}")
    typer.echo(f"Snapshot: {project.source_snapshot}")
    typer.echo(f"Created: {local_time(project.created_at)}")
    runs = store.list_runs(name)
    if not runs:
        typer.echo("\nNo runs.")
        return
    statuses = {run.id: run_status_text(store, run) for run in runs}
    tally = Counter(statuses.values())
    counts = ", ".join(f"{status} {count}" for status, count in sorted(tally.items()))
    typer.echo(f"\nRuns: {len(runs)} ({counts})")
    rows = [
        (
            run.id,
            statuses[run.id],
            run.flow_name,
            local_time(run.started_at),
            run_cost_text(store.list_node_runs(run.id)),
            visible(run.note or ""),
        )
        for run in reversed(runs[-LATEST_RUNS:])
    ]
    print_history(
        Console(),
        f"Latest {len(rows)} runs",
        ("Run", "Status", "Flow", "Started", "Cost", "Note"),
        rows,
        keys=("Run", "Status"),
        first_key_alone=True,
    )


def stdin_is_terminal() -> bool:
    return sys.stdin.isatty()


def _plan_removal(store: LocalRunStore, name: str) -> ProjectRemoval | None:
    try:
        return store.plan_project_removal(name)
    except InvalidIdentifierError as error:
        fail(str(error))
    except ProjectNotFoundError:
        return None


def _refuse_while_held(store: LocalRunStore, removal: ProjectRemoval) -> None:
    for run in removal.runs:
        if store.is_run_held(run):
            fail(f"run {run.id} is in progress in another process; nothing was deleted")


def _confirm_removal(name: str, removal: ProjectRemoval, *, yes: bool) -> None:
    if removal.registered:
        typer.echo(f"This deletes project {name} for good.")
    else:
        typer.echo(f"Project {name} has no record, only leftovers. This deletes them for good.")
    typer.echo(f"Runs: {len(removal.runs)}")
    typer.echo(f"Score records: {removal.score_records}")
    folder = "none" if removal.directory is None else visible(str(removal.directory))
    typer.echo(f"Folder: {folder}")
    if yes:
        return
    if not stdin_is_terminal():
        fail("there is no terminal to ask for the project name; pass --yes to delete anyway")
    if typer.prompt("Type the project name again to delete it") != name:
        fail("the name typed does not match; nothing was deleted")


@project_app.command("delete")
def delete(
    name: Annotated[str, typer.Argument(help="Project name.")],
    *,
    yes: Annotated[
        bool, typer.Option("--yes", help="Delete without asking for the project name again.")
    ] = False,
) -> None:
    """Delete a project, its runs, score records and files for good."""
    home = muninn_home()
    store = LocalRunStore(home)
    removal = _plan_removal(store, name)
    if removal is None:
        fail(f"project {name!r} does not exist")
    _refuse_while_held(store, removal)
    _confirm_removal(name, removal, yes=yes)
    if _plan_removal(store, name) != removal:
        fail(f"project {name} changed while the delete waited; nothing was deleted. Run it again")
    _refuse_while_held(store, removal)
    try:
        if removal.runs:
            with open_checkpointer(home) as saver:
                for run_id in removal.run_ids:
                    saver.delete_thread(run_id)
        store.delete_project_rows(removal)
        store.delete_project_directory(removal)
    except (OSError, sqlite3.Error, ProjectChangedError) as error:
        fail(f"the delete stopped: {error}. Run the command again to finish it")
    typer.echo(f"Deleted project {name}")
