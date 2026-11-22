import contextlib
import os
import shutil
import sqlite3
import stat
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from benchmarks.scoring.authorization_score import AuthorizationCounts
from benchmarks.scoring.history import ScoreHistory
from benchmarks.scoring.score import Counts
from benchmarks.scoring.vulnerability_score import VulnerabilityCounts
from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import provider_for
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core.flow import load_flow
from muninn.core.models import Project, Run, RunStatus
from muninn.core.results import RESULT_SCHEMAS
from muninn.flow.runner import Engine
from sample_prices import sample_prices

runner = CliRunner()

BY_RUN_ID = {
    "node_runs": "run_id",
    "bench_scores": "run_id",
    "vulnerability_scores": "run_id",
    "authorization_scores": "run_id",
    "checkpoints": "thread_id",
    "writes": "thread_id",
}


@pytest.fixture(autouse=True)
def _demo_schemas(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, schema in SCHEMAS.items():
        monkeypatch.setitem(RESULT_SCHEMAS, name, schema)


@dataclass
class Made:
    name: str
    run_ids: list[str]


def make_project(home: Path, tmp_path: Path, name: str, *, runs: int = 2) -> Made:
    store = LocalRunStore(home)
    project = create_project(store, tmp_path / name, name)
    flow = load_flow(write_flow(tmp_path / name / "flow"), SCHEMAS)
    history = ScoreHistory(home)
    run_ids = []
    with open_checkpointer(home) as saver:
        engine = Engine(store, provider_for(demo_model()), saver, SCHEMAS, prices=sample_prices())
        for _ in range(runs):
            run = engine.start(project, flow)
            assert run.status is RunStatus.SUCCEEDED
            run_ids.append(run.id)
            history.save(
                run.id, "dev", name, Counts(1, 1, 0, 0, 0, 0, 0, 1, 1), snapshot_matches=True
            )
            history.save_vulnerabilities(
                run.id, "dev", name, VulnerabilityCounts(1, 1, 0, 0, 0, 0, 0)
            )
            history.save_authorization(
                run.id,
                "dev",
                name,
                AuthorizationCounts(1, 0, 0, 0, 0, 0),
                snapshot_matches=True,
            )
    return Made(name, run_ids)


def records(home: Path, run_ids: list[str]) -> dict[str, int]:
    marks = ",".join("?" * len(run_ids))
    with closing(sqlite3.connect(home / "muninn.db")) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        counts = {
            table: conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {column} IN ({marks})",  # noqa: S608
                run_ids,
            ).fetchone()[0]
            for table, column in BY_RUN_ID.items()
            if table in tables
        }
        counts["runs"] = conn.execute(
            f"SELECT COUNT(*) FROM runs WHERE id IN ({marks})",  # noqa: S608
            run_ids,
        ).fetchone()[0]
    return counts


def project_names(home: Path) -> list[str]:
    return [project.name for project in LocalRunStore(home).list_projects()]


def files_of(home: Path, name: str) -> list[str]:
    directory = home / "projects" / name
    return sorted(str(path.relative_to(home)) for path in directory.rglob("*"))


def delete(*arguments: str, answer: str | None = None) -> str:
    result = runner.invoke(
        app, ["project", "delete", *arguments], input=None if answer is None else answer + "\n"
    )
    return f"{result.exit_code}\n{result.output}"


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("muninn.cli.project.stdin_is_terminal", lambda: True)


@dataclass
class Two:
    demo: Made
    other: Made
    home: Path


@pytest.fixture
def two(muninn_home: Path, tmp_path: Path) -> Two:
    return Two(
        make_project(muninn_home, tmp_path, "demo"),
        make_project(muninn_home, tmp_path, "other"),
        muninn_home,
    )


def test_a_confirmed_delete_removes_the_project_and_every_record_of_it(two: Two) -> None:
    before_other = records(two.home, two.other.run_ids)
    files_before = files_of(two.home, "other")
    assert all(count > 0 for count in records(two.home, two.demo.run_ids).values())

    result = runner.invoke(app, ["project", "delete", "demo", "--yes"])

    assert result.exit_code == 0, result.output
    assert "Runs: 2" in result.output
    assert "Score records: 6" in result.output
    assert str(two.home / "projects" / "demo") in result.output
    assert "Deleted project demo" in result.output
    assert project_names(two.home) == ["other"]
    assert not (two.home / "projects" / "demo").exists()
    assert set(records(two.home, two.demo.run_ids).values()) == {0}
    assert records(two.home, two.other.run_ids) == before_other
    assert files_of(two.home, "other") == files_before
    assert "demo" not in runner.invoke(app, ["project", "list"]).output


def test_the_checkpoints_of_the_runs_are_removed_through_the_saver(two: Two) -> None:
    def threads(run_ids: list[str]) -> list[int]:
        with open_checkpointer(two.home) as saver:
            return [
                len(list(saver.list({"configurable": {"thread_id": run_id}}))) for run_id in run_ids
            ]

    kept = threads(two.other.run_ids)
    assert all(count > 0 for count in threads(two.demo.run_ids))
    assert all(count > 0 for count in kept)

    runner.invoke(app, ["project", "delete", "demo", "--yes"])

    assert threads(two.demo.run_ids) == [0, 0]
    assert threads(two.other.run_ids) == kept


def test_typing_the_name_again_confirms_the_delete(two: Two, terminal: None) -> None:
    output = delete("demo", answer="demo")

    assert output.startswith("0\n")
    assert "Deleted project demo" in output
    assert project_names(two.home) == ["other"]
    assert not (two.home / "projects" / "demo").exists()


def test_a_wrong_name_at_the_question_deletes_nothing(two: Two, terminal: None) -> None:
    before = (records(two.home, two.demo.run_ids), files_of(two.home, "demo"))

    output = delete("demo", answer="other")

    assert output.startswith("1\n")
    assert "does not match" in output
    assert project_names(two.home) == ["demo", "other"]
    assert (records(two.home, two.demo.run_ids), files_of(two.home, "demo")) == before


def test_without_a_terminal_and_without_yes_nothing_is_deleted(two: Two) -> None:
    before = (records(two.home, two.demo.run_ids), files_of(two.home, "demo"))

    output = delete("demo")

    assert output.startswith("1\n")
    assert "--yes" in output
    assert project_names(two.home) == ["demo", "other"]
    assert (records(two.home, two.demo.run_ids), files_of(two.home, "demo")) == before


def test_a_run_held_by_another_process_blocks_the_delete(two: Two) -> None:
    store = LocalRunStore(two.home)
    held = store.get_run(two.demo.run_ids[1])
    before = (records(two.home, two.demo.run_ids), files_of(two.home, "demo"))

    with store.hold_run(held):
        result = runner.invoke(app, ["project", "delete", "demo", "--yes"])

    assert result.exit_code == 1
    assert f"run {held.id} is in progress" in result.output
    assert project_names(two.home) == ["demo", "other"]
    assert (records(two.home, two.demo.run_ids), files_of(two.home, "demo")) == before


def test_a_run_that_starts_while_the_name_is_typed_blocks_the_delete(
    two: Two, terminal: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = LocalRunStore(two.home)
    resumed = store.get_run(two.demo.run_ids[0])
    before = (records(two.home, two.demo.run_ids), files_of(two.home, "demo"))
    holding = contextlib.ExitStack()

    def type_the_name_while_a_run_resumes(*args: object, **kwargs: object) -> str:
        holding.enter_context(store.hold_run(resumed))
        return "demo"

    monkeypatch.setattr("muninn.cli.project.typer.prompt", type_the_name_while_a_run_resumes)
    with holding:
        result = runner.invoke(app, ["project", "delete", "demo"])

    assert result.exit_code == 1
    assert f"run {resumed.id} is in progress" in result.output
    assert project_names(two.home) == ["demo", "other"]
    assert (records(two.home, two.demo.run_ids), files_of(two.home, "demo")) == before


def test_read_only_files_and_directories_in_the_snapshot_are_deleted(
    muninn_home: Path, tmp_path: Path
) -> None:
    made = make_project(muninn_home, tmp_path, "demo", runs=1)
    protected = muninn_home / "projects" / "demo" / "source" / "locked"
    (protected / "inner" / "deep").mkdir(parents=True)
    (protected / "inner" / "deep" / "leaf.py").write_text("x = 1\n")
    (protected / "secret.py").write_text("y = 2\n")
    for path, mode in (
        (protected / "inner" / "deep" / "leaf.py", 0o444),
        (protected / "inner" / "deep", 0o000),
        (protected / "inner", 0o500),
        (protected / "secret.py", 0o444),
        (protected, 0o555),
    ):
        path.chmod(mode)

    result = runner.invoke(app, ["project", "delete", "demo", "--yes"])

    assert result.exit_code == 0, result.output
    assert not (muninn_home / "projects" / "demo").exists()
    assert set(records(muninn_home, made.run_ids).values()) == {0}


def test_the_name_of_a_folder_without_a_project_row_is_deleted_after_the_same_question(
    muninn_home: Path, tmp_path: Path, terminal: None
) -> None:
    leftover = muninn_home / "projects" / "ghost" / "runs" / "20261101-000001-abcd"
    leftover.mkdir(parents=True)
    (leftover / "run.lock").write_text("")
    kept = make_project(muninn_home, tmp_path, "demo", runs=1)

    refused = delete("ghost", answer="nope")
    assert refused.startswith("1\n")
    assert leftover.exists()

    output = delete("ghost", answer="ghost")

    assert output.startswith("0\n")
    assert "only a leftover folder" in output
    assert "Deleted project ghost" in output
    assert not (muninn_home / "projects" / "ghost").exists()
    assert project_names(muninn_home) == ["demo"]
    assert all(count > 0 for count in records(muninn_home, kept.run_ids).values())


def test_a_name_with_neither_a_project_nor_a_folder_fails(muninn_home: Path) -> None:
    result = runner.invoke(app, ["project", "delete", "nope", "--yes"])

    assert result.exit_code == 1
    assert "error: project 'nope' does not exist" in result.output


def test_a_name_that_is_not_a_safe_directory_name_deletes_nothing(
    muninn_home: Path, tmp_path: Path
) -> None:
    outside = muninn_home.parent / "escape"
    outside.mkdir()

    result = runner.invoke(app, ["project", "delete", "../escape", "--yes"])

    assert result.exit_code == 1
    assert "invalid project name" in result.output
    assert outside.exists()


def test_a_database_that_never_had_score_or_checkpoint_tables_works(
    muninn_home: Path, tmp_path: Path
) -> None:
    store = LocalRunStore(muninn_home)
    source = tmp_path / "src"
    source.mkdir()
    (source / "a.py").write_text("x = 1\n")
    store.project_dir("demo").mkdir(parents=True)
    store.add_project(
        Project(name="demo", source=str(source), source_snapshot="s", created_at=datetime.now(UTC))
    )
    run_id = "20261101-000001-abcd"
    store.save_run(
        Run(
            id=run_id,
            project="demo",
            flow_name="scan",
            flow_sha256="0" * 64,
            source_snapshot="s",
            status=RunStatus.SUCCEEDED,
            started_at=datetime.now(UTC),
        )
    )
    with closing(sqlite3.connect(muninn_home / "muninn.db")) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    assert tables.isdisjoint({"bench_scores", "checkpoints", "writes"})

    result = runner.invoke(app, ["project", "delete", "demo", "--yes"])

    assert result.exit_code == 0, result.output
    assert "Score records: 0" in result.output
    assert project_names(muninn_home) == []
    assert records(muninn_home, [run_id])["runs"] == 0
    assert not (muninn_home / "projects" / "demo").exists()


def test_a_delete_that_stopped_after_the_checkpoints_is_finished_by_running_it_again(
    two: Two, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(self: LocalRunStore, removal: object) -> None:
        raise OSError("disk went away")

    with monkeypatch.context() as patch:
        patch.setattr(LocalRunStore, "delete_project_rows", explode)
        stopped = runner.invoke(app, ["project", "delete", "demo", "--yes"])
    assert stopped.exit_code == 1
    assert "Run the command again" in stopped.output
    assert project_names(two.home) == ["demo", "other"]
    assert records(two.home, two.demo.run_ids)["runs"] == 2

    again = runner.invoke(app, ["project", "delete", "demo", "--yes"])

    assert again.exit_code == 0, again.output
    assert project_names(two.home) == ["other"]
    assert set(records(two.home, two.demo.run_ids).values()) == {0}
    assert not (two.home / "projects" / "demo").exists()


def test_a_delete_that_stopped_after_the_rows_is_finished_by_running_it_again(
    two: Two, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(self: LocalRunStore, removal: object) -> None:
        raise OSError("disk went away")

    with monkeypatch.context() as patch:
        patch.setattr(LocalRunStore, "delete_project_directory", explode)
        stopped = runner.invoke(app, ["project", "delete", "demo", "--yes"])
    assert stopped.exit_code == 1
    assert "Run the command again" in stopped.output
    assert project_names(two.home) == ["other"]
    assert (two.home / "projects" / "demo").exists()

    again = runner.invoke(app, ["project", "delete", "demo", "--yes"])

    assert again.exit_code == 0, again.output
    assert "only a leftover folder" in again.output
    assert not (two.home / "projects" / "demo").exists()
    assert project_names(two.home) == ["other"]


def test_a_folder_that_is_half_removed_is_finished_by_running_it_again(two: Two) -> None:
    folder = two.home / "projects" / "demo"
    runner.invoke(app, ["project", "delete", "demo", "--yes"])
    (folder / "runs" / "left").mkdir(parents=True)
    (folder / "runs" / "left" / "x.json").write_text("{}")

    again = runner.invoke(app, ["project", "delete", "demo", "--yes"])

    assert again.exit_code == 0, again.output
    assert not folder.exists()


def test_a_name_that_differs_only_in_case_from_a_project_deletes_nothing(
    muninn_home: Path, tmp_path: Path
) -> None:
    made = make_project(muninn_home, tmp_path, "Demo", runs=1)
    before = (records(muninn_home, made.run_ids), files_of(muninn_home, "Demo"))

    output = delete("demo", "--yes")

    assert output.startswith("1\n")
    assert "project 'demo' does not exist" in output
    assert project_names(muninn_home) == ["Demo"]
    assert (records(muninn_home, made.run_ids), files_of(muninn_home, "Demo")) == before


def test_a_run_added_while_the_name_is_typed_stops_the_delete_before_anything_goes(
    two: Two, terminal: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = LocalRunStore(two.home)
    first = store.get_run(two.demo.run_ids[0])
    before = (records(two.home, two.demo.run_ids), files_of(two.home, "demo"))

    def type_the_name_while_a_run_is_added(*args: object, **kwargs: object) -> str:
        store.save_run(
            Run(
                id="20270101-000000-abcd",
                project="demo",
                flow_name=first.flow_name,
                flow_sha256=first.flow_sha256,
                source_snapshot=first.source_snapshot,
                status=RunStatus.SUCCEEDED,
                started_at=datetime(2027, 1, 1, tzinfo=UTC),
            )
        )
        return "demo"

    monkeypatch.setattr("muninn.cli.project.typer.prompt", type_the_name_while_a_run_is_added)
    result = runner.invoke(app, ["project", "delete", "demo"])

    assert result.exit_code == 1
    assert "changed" in result.output
    assert "demo" in project_names(two.home)
    assert (records(two.home, two.demo.run_ids), files_of(two.home, "demo")) == before


def test_a_project_replaced_while_the_name_is_typed_is_not_deleted(
    muninn_home: Path, tmp_path: Path, terminal: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_project(muninn_home, tmp_path, "demo", runs=0)

    def type_the_name_while_the_project_is_replaced(*args: object, **kwargs: object) -> str:
        with closing(sqlite3.connect(muninn_home / "muninn.db")) as conn, conn:
            conn.execute("UPDATE projects SET created_at = '2027-01-01T00:00:00+00:00'")
        return "demo"

    monkeypatch.setattr(
        "muninn.cli.project.typer.prompt", type_the_name_while_the_project_is_replaced
    )
    result = runner.invoke(app, ["project", "delete", "demo"])

    assert result.exit_code == 1
    assert "changed" in result.output
    assert project_names(muninn_home) == ["demo"]
    assert (muninn_home / "projects" / "demo" / "source").is_dir()


@pytest.mark.skipif(not hasattr(os, "chflags"), reason="needs BSD file flags")
def test_a_file_the_user_locked_in_the_source_is_deleted_with_the_snapshot(
    muninn_home: Path, tmp_path: Path
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    locked = source / "locked.py"
    locked.write_text("x = 1\n")
    os.chflags(locked, stat.UF_IMMUTABLE)
    try:
        created = runner.invoke(app, ["project", "create", "demo", "--source", str(source)])
        assert created.exit_code == 0, created.output

        output = delete("demo", "--yes")
    finally:
        os.chflags(locked, 0)
        leftover = muninn_home / "projects" / "demo" / "source" / "locked.py"
        if leftover.exists():
            os.chflags(leftover, 0)

    assert output.startswith("0\n"), output
    assert not (muninn_home / "projects" / "demo").exists()


def test_a_project_whose_folder_is_gone_does_not_take_the_folder_of_a_case_alias(
    muninn_home: Path, tmp_path: Path
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("x = 1\n")
    assert runner.invoke(app, ["project", "create", "FOO", "--source", str(source)]).exit_code == 0
    shutil.rmtree(muninn_home / "projects" / "FOO")
    assert runner.invoke(app, ["project", "create", "foo", "--source", str(source)]).exit_code == 0
    before = files_of(muninn_home, "foo")

    output = delete("FOO", "--yes")

    assert output.startswith("0\n"), output
    assert project_names(muninn_home) == ["foo"]
    assert files_of(muninn_home, "foo") == before
    assert before


def test_runs_left_without_a_project_row_are_shown_before_they_are_deleted(
    two: Two, terminal: None
) -> None:
    with closing(sqlite3.connect(two.home / "muninn.db")) as conn, conn:
        conn.execute("DELETE FROM projects WHERE name = 'demo'")

    output = delete("demo", answer="demo")

    assert output.startswith("0\n"), output
    assert "Runs: 2" in output
    assert "Score records: 6" in output
    assert records(two.home, two.demo.run_ids)["runs"] == 0
