import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, NoReturn

import typer
from rich.console import Console
from rich.table import Table

from muninn.adapters.paths import muninn_home
from muninn.adapters.run_store import LocalRunStore
from muninn.adapters.source_snapshot import snapshot_source
from muninn.core.errors import InvalidIdentifierError, ProjectExistsError
from muninn.core.models import Project, validate_identifier

project_app = typer.Typer(name="project", help="Manage projects.", no_args_is_help=True)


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
    home = muninn_home()
    if home.resolve().is_relative_to(source):
        _fail(f"MUNINN_HOME {home} is inside the source {source}")
    store = LocalRunStore(home)
    try:
        validate_identifier(name, "project name")
    except InvalidIdentifierError as error:
        _fail(str(error))
    if any(existing.name == name for existing in store.list_projects()):
        _fail(f"project {name!r} already exists")
    project_dir = store.project_dir(name)
    try:
        project_dir.mkdir(parents=True)
    except FileExistsError:
        _fail(f"{project_dir} already exists")
    try:
        snapshot = snapshot_source(source, project_dir / "source")
    except OSError as error:
        shutil.rmtree(project_dir, ignore_errors=True)
        _fail(f"could not copy {source}: {error}")
    try:
        store.add_project(
            Project(
                name=name,
                source=str(source),
                source_snapshot=snapshot,
                created_at=datetime.now(UTC),
            )
        )
    except ProjectExistsError as error:
        _fail(str(error))
    typer.echo(f"Created project {name} ({snapshot})")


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
            project.created_at.strftime("%Y-%m-%d %H:%M"),
        )
    Console().print(table)


def _fail(message: str) -> NoReturn:
    typer.echo(f"error: {message}", err=True)
    raise typer.Exit(1)
