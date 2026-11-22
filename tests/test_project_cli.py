from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.cli.common import local_time
from muninn.core.models import Billing, NodeRun, NodeStatus, Run, RunStatus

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


WIDE = {"COLUMNS": "200"}
BEGIN = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)


def add_run(
    store: LocalRunStore,
    number: int,
    status: RunStatus = RunStatus.SUCCEEDED,
    *,
    cost: float | None = None,
    note: str | None = None,
    flow: str = "scan",
) -> str:
    run_id = f"20261101-{number:06d}-abcd"
    store.save_run(
        Run(
            id=run_id,
            project="demo",
            flow_name=flow,
            flow_sha256="0" * 64,
            source_snapshot="content-sha256:0",
            status=status,
            started_at=BEGIN + timedelta(hours=number),
            note=note,
        )
    )
    if cost is not None:
        store.save_node_run(
            NodeRun(
                run_id=run_id,
                node_id="vulnerabilities",
                position=0,
                kind="agent",
                status=NodeStatus.SUCCEEDED,
                billing=Billing.API,
                cost_usd=cost,
            )
        )
    return run_id


def test_show_prints_the_facts_of_the_project(source: Path, muninn_home: Path) -> None:
    runner.invoke(app, ["project", "create", "demo", "--source", str(source)])
    [saved] = LocalRunStore(muninn_home).list_projects()

    result = runner.invoke(app, ["project", "show", "demo"], env=WIDE)

    assert result.exit_code == 0, result.output
    assert "Project demo" in result.output
    assert f"Source: {source.resolve()}" in result.output
    assert f"Snapshot: {saved.source_snapshot}" in result.output
    assert f"Created: {local_time(saved.created_at)}" in result.output


def test_show_of_a_project_without_runs_says_so_instead_of_printing_a_table(
    source: Path,
) -> None:
    runner.invoke(app, ["project", "create", "demo", "--source", str(source)])

    result = runner.invoke(app, ["project", "show", "demo"], env=WIDE)

    assert result.exit_code == 0
    assert "No runs." in result.output
    assert "Flow" not in result.output


def test_show_counts_the_runs_by_status(source: Path, muninn_home: Path) -> None:
    runner.invoke(app, ["project", "create", "demo", "--source", str(source)])
    store = LocalRunStore(muninn_home)
    for number, status in enumerate(
        [
            RunStatus.SUCCEEDED,
            RunStatus.SUCCEEDED,
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
            RunStatus.STOPPED,
        ]
    ):
        add_run(store, number, status)

    result = runner.invoke(app, ["project", "show", "demo"], env=WIDE)

    assert "Runs: 5 (failed 1, stopped 1, succeeded 3)" in result.output


def test_show_marks_a_running_run_nobody_holds_as_stale(source: Path, muninn_home: Path) -> None:
    runner.invoke(app, ["project", "create", "demo", "--source", str(source)])
    add_run(LocalRunStore(muninn_home), 1, RunStatus.RUNNING)

    result = runner.invoke(app, ["project", "show", "demo"], env=WIDE)

    assert "Runs: 1 (running (stale) 1)" in result.output
    assert "running (stale)" in result.output.split("Latest")[1]


def test_show_lists_only_the_five_latest_runs_newest_first(source: Path, muninn_home: Path) -> None:
    runner.invoke(app, ["project", "create", "demo", "--source", str(source)])
    store = LocalRunStore(muninn_home)
    ids = [add_run(store, number) for number in range(1, 8)]

    result = runner.invoke(app, ["project", "show", "demo"], env=WIDE)

    assert "Runs: 7 (succeeded 7)" in result.output
    assert "Latest 5 runs" in result.output
    shown = [line.split()[1] for line in result.output.splitlines() if "20261101-" in line]
    assert shown == list(reversed(ids[2:]))
    assert ids[0] not in result.output
    assert ids[1] not in result.output


def test_show_prints_flow_cost_and_note_of_each_run(source: Path, muninn_home: Path) -> None:
    runner.invoke(app, ["project", "create", "demo", "--source", str(source)])
    store = LocalRunStore(muninn_home)
    add_run(store, 1, cost=0.0432, note="baseline", flow="detect")
    add_run(store, 2)

    result = runner.invoke(app, ["project", "show", "demo"], env=WIDE)

    [priced] = [line for line in result.output.splitlines() if "20261101-000001" in line]
    assert "detect" in priced
    assert "$0.04 (api)" in priced
    assert "baseline" in priced
    [free] = [line for line in result.output.splitlines() if "20261101-000002" in line]
    assert "scan" in free


def test_show_in_a_narrow_terminal_cuts_no_cell(source: Path, muninn_home: Path) -> None:
    runner.invoke(app, ["project", "create", "demo", "--source", str(source)])
    store = LocalRunStore(muninn_home)
    run_id = add_run(store, 1, cost=0.0432, note="a-label-with-a-long-name", flow="detect-controls")

    result = runner.invoke(app, ["project", "show", "demo"], env={"COLUMNS": "60"})

    assert "…" not in result.output
    for cell in (run_id, "succeeded", "detect-controls", "$0.04 (api)", "a-label-with-a-long-name"):
        assert cell in result.output


def test_show_only_counts_the_runs_of_that_project(source: Path, muninn_home: Path) -> None:
    runner.invoke(app, ["project", "create", "demo", "--source", str(source)])
    runner.invoke(app, ["project", "create", "other", "--source", str(source)])
    store = LocalRunStore(muninn_home)
    add_run(store, 1)
    store.save_run(
        Run(
            id="20261101-000009-abcd",
            project="other",
            flow_name="scan",
            flow_sha256="0" * 64,
            source_snapshot="content-sha256:0",
            status=RunStatus.FAILED,
            started_at=BEGIN,
        )
    )

    result = runner.invoke(app, ["project", "show", "demo"], env=WIDE)

    assert "Runs: 1 (succeeded 1)" in result.output
    assert "20261101-000009-abcd" not in result.output


def test_show_of_an_unknown_project_fails_with_an_error(source: Path) -> None:
    runner.invoke(app, ["project", "create", "demo", "--source", str(source)])

    result = runner.invoke(app, ["project", "show", "nope"])

    assert result.exit_code == 1
    assert "error: project 'nope' does not exist" in result.output


def test_show_prints_a_note_with_square_brackets_as_it_was_saved(
    source: Path, muninn_home: Path
) -> None:
    runner.invoke(app, ["project", "create", "demo", "--source", str(source)])
    add_run(LocalRunStore(muninn_home), 1, note="compare [baseline] with [/docs]")

    result = runner.invoke(app, ["project", "show", "demo"], env=WIDE)

    assert result.exit_code == 0
    assert "compare [baseline] with [/docs]" in result.output


def test_show_gives_a_run_the_same_status_in_the_count_and_in_the_table(
    source: Path, muninn_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner.invoke(app, ["project", "create", "demo", "--source", str(source)])
    add_run(LocalRunStore(muninn_home), 1, RunStatus.RUNNING)
    held = iter([True, False, False, False])
    monkeypatch.setattr(LocalRunStore, "is_run_held", lambda self, run: next(held))

    result = runner.invoke(app, ["project", "show", "demo"], env=WIDE)

    assert "Runs: 1 (running 1)" in result.output
    assert "(stale)" not in result.output


def test_show_writes_out_a_control_character_of_the_source_path(
    tmp_path: Path, muninn_home: Path
) -> None:
    directory = tmp_path / "odd\rname"
    directory.mkdir()
    (directory / "app.py").write_text("x = 1\n")
    runner.invoke(app, ["project", "create", "demo", "--source", str(directory)])

    result = runner.invoke(app, ["project", "show", "demo"])

    assert "\r" not in result.output
    assert "odd\\rname" in result.output


def test_show_in_a_very_narrow_terminal_keeps_the_run_id_whole(
    source: Path, muninn_home: Path
) -> None:
    runner.invoke(app, ["project", "create", "demo", "--source", str(source)])
    run_id = add_run(LocalRunStore(muninn_home), 1, RunStatus.RUNNING)

    result = runner.invoke(app, ["project", "show", "demo"], env={"COLUMNS": "40"})

    assert "running (stale)" in " ".join(result.output.split())
    assert run_id in result.output
