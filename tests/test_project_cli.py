from pathlib import Path

import pytest
from typer.testing import CliRunner

from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app

runner = CliRunner()


@pytest.fixture
def source(tmp_path: Path) -> Path:
    directory = tmp_path / "vampi"
    (directory / "api_views").mkdir(parents=True)
    (directory / "api_views" / "users.py").write_text("def users(): ...\n")
    return directory


def test_bare_project_group_exits_two_and_lists_its_actions() -> None:
    result = runner.invoke(app, ["project"])

    assert result.exit_code == 2
    assert "create" in result.output
    assert "list" in result.output


def test_create_copies_the_source_and_records_the_project(source: Path, muninn_home: Path) -> None:
    result = runner.invoke(app, ["project", "create", "demo", "--source", str(source)])

    assert result.exit_code == 0, result.output
    assert "Created project demo (content-sha256:" in result.output
    copied = muninn_home / "projects" / "demo" / "source" / "api_views" / "users.py"
    assert copied.read_text() == "def users(): ...\n"
    [saved] = LocalRunStore(muninn_home).list_projects()
    assert (saved.name, saved.source) == ("demo", str(source.resolve()))
    assert saved.source_snapshot in result.output


def test_the_copy_is_unaffected_by_later_edits_to_the_source(
    source: Path, muninn_home: Path
) -> None:
    runner.invoke(app, ["project", "create", "demo", "--source", str(source)])

    (source / "api_views" / "users.py").write_text("changed\n")

    copied = muninn_home / "projects" / "demo" / "source" / "api_views" / "users.py"
    assert copied.read_text() == "def users(): ...\n"


def test_list_shows_created_projects(source: Path) -> None:
    runner.invoke(app, ["project", "create", "demo", "--source", str(source)])
    runner.invoke(app, ["project", "create", "other", "--source", str(source)])

    result = runner.invoke(app, ["project", "list"])

    assert result.exit_code == 0
    assert "demo" in result.output
    assert "other" in result.output


def test_list_with_no_projects_says_so() -> None:
    result = runner.invoke(app, ["project", "list"])

    assert result.exit_code == 0
    assert "No projects." in result.output


def test_creating_an_existing_project_fails_and_keeps_the_first(
    source: Path, muninn_home: Path
) -> None:
    runner.invoke(app, ["project", "create", "demo", "--source", str(source)])
    (source / "extra.py").write_text("x = 1\n")

    result = runner.invoke(app, ["project", "create", "demo", "--source", str(source)])

    assert result.exit_code == 1
    assert "already exists" in result.output
    assert not (muninn_home / "projects" / "demo" / "source" / "extra.py").exists()


def test_create_rejects_a_name_that_is_not_a_safe_directory_name(
    source: Path, muninn_home: Path
) -> None:
    result = runner.invoke(app, ["project", "create", "../escape", "--source", str(source)])

    assert result.exit_code == 1
    assert "invalid project name" in result.output
    assert not (muninn_home.parent / "escape").exists()


def test_create_with_a_missing_source_fails_without_a_project(
    tmp_path: Path, muninn_home: Path
) -> None:
    result = runner.invoke(app, ["project", "create", "demo", "--source", str(tmp_path / "nope")])

    assert result.exit_code == 2
    assert LocalRunStore(muninn_home).list_projects() == []


def test_a_failed_copy_leaves_no_project_behind(
    source: Path, muninn_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(_source: Path, _destination: Path) -> str:
        raise PermissionError("denied")

    monkeypatch.setattr("muninn.cli.project.snapshot_source", explode)

    result = runner.invoke(app, ["project", "create", "demo", "--source", str(source)])

    assert result.exit_code == 1
    assert LocalRunStore(muninn_home).list_projects() == []
    assert not (muninn_home / "projects" / "demo").exists()


def test_create_refuses_a_muninn_home_inside_the_source(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MUNINN_HOME", str(source / ".muninn"))

    result = runner.invoke(app, ["project", "create", "demo", "--source", str(source)])

    assert result.exit_code == 1
    assert "inside the source" in result.output
    assert not (source / ".muninn").exists()


def test_a_leftover_project_directory_is_reported_and_never_deleted(
    source: Path, muninn_home: Path
) -> None:
    leftover = muninn_home / "projects" / "demo" / "runs"
    leftover.mkdir(parents=True)

    result = runner.invoke(app, ["project", "create", "demo", "--source", str(source)])

    assert result.exit_code == 1
    assert "already exists" in result.output
    assert leftover.exists()
    assert LocalRunStore(muninn_home).list_projects() == []
