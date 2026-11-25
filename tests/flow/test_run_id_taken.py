from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import FakeToolRunner, provider_for
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.core import errors
from muninn.core.errors import RunNotResumableError
from muninn.core.flow import load_flow
from muninn.core.models import Project, Run, RunStatus
from muninn.flow import runner as runner_module
from muninn.flow.runner import Engine
from sample_prices import sample_prices

OPERATIONS = ["start", "rerun", "question", "update"]


@dataclass
class Env:
    store: LocalRunStore
    project: Project
    engine: Engine
    flow_path: Path
    home: Path
    tmp_path: Path

    def start(self, project: Project | None = None) -> Run:
        run = self.engine.start(project or self.project, load_flow(self.flow_path, SCHEMAS))
        assert run.status is RunStatus.SUCCEEDED, run.stop_reason
        return run

    def operate(self, operation: str, source: Run) -> Run:
        if operation == "start":
            return self.engine.start(self.project, load_flow(self.flow_path, SCHEMAS))
        if operation == "rerun":
            return self.engine.rerun(source.id, load_flow(self.flow_path, SCHEMAS), "auth")
        update = operation == "update"
        return self.engine.chat(source.id, "auth", "Why is it public?", update=update).run

    def draws(self, monkeypatch: pytest.MonkeyPatch, *ids: str) -> list[str]:
        drawn: list[str] = []
        pending = iter(ids)

        def draw(now: object) -> str:
            drawn.append(next(pending))
            return drawn[-1]

        monkeypatch.setattr(runner_module, "new_run_id", draw)
        return drawn

    def always_draws(self, monkeypatch: pytest.MonkeyPatch, run_id: str) -> list[str]:
        drawn: list[str] = []

        def draw(now: object) -> str:
            drawn.append(run_id)
            return run_id

        monkeypatch.setattr(runner_module, "new_run_id", draw)
        return drawn

    def other_project(self) -> Project:
        return create_project(self.store, self.tmp_path / "other", "other")

    def record(self, run: Run) -> dict[str, Any]:
        nodes = self.store.list_node_runs(run.id)
        folder = self.home / "projects" / run.project / "runs" / run.id
        return {
            "run": self.store.get_run(run.id),
            "flow": self.store.read_flow(run.id),
            "rows": nodes,
            "results": {n.node_id: self.store.read_node_result(run.id, n.node_id) for n in nodes},
            "messages": {n.node_id: self.store.read_messages(run.id, n.node_id) for n in nodes},
            "files": {
                str(p.relative_to(folder)): p.read_bytes()
                for p in sorted(folder.rglob("*"))
                if p.is_file()
            },
        }

    def run_folders(self, project: str) -> list[str]:
        root = self.home / "projects" / project / "runs"
        return sorted(p.name for p in root.iterdir()) if root.exists() else []

    def statuses(self) -> dict[str, RunStatus]:
        return {run.id: run.status for run in self.store.list_runs()}


@pytest.fixture
def env(muninn_home: Path, tmp_path: Path) -> Iterator[Env]:
    store = LocalRunStore(muninn_home)
    with open_checkpointer(muninn_home) as saver:
        yield Env(
            store=store,
            project=create_project(store, tmp_path),
            engine=Engine(
                store,
                provider_for(demo_model()),
                saver,
                SCHEMAS,
                tool_runner=FakeToolRunner(),
                prices=sample_prices(),
            ),
            flow_path=write_flow(tmp_path / "flow"),
            home=muninn_home,
            tmp_path=tmp_path,
        )


@pytest.mark.parametrize("operation", OPERATIONS)
def test_a_new_run_whose_first_id_is_taken_draws_another_and_leaves_the_existing_run_alone(
    env: Env, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    existing = env.start()
    before = env.record(existing)
    folders = env.run_folders("demo")
    drawn = env.draws(monkeypatch, existing.id, "20260101-000000-0001")

    new = env.operate(operation, existing)

    assert drawn == [existing.id, "20260101-000000-0001"]
    assert new.id == "20260101-000000-0001"
    assert new.status is RunStatus.SUCCEEDED
    assert env.record(existing) == before
    assert env.run_folders("demo") == sorted([*folders, new.id])
    assert env.statuses() == {existing.id: RunStatus.SUCCEEDED, new.id: RunStatus.SUCCEEDED}


@pytest.mark.parametrize("operation", OPERATIONS)
def test_a_new_run_whose_id_is_held_by_another_process_draws_another(
    env: Env, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    source = env.start()
    existing = env.start()
    before = env.record(existing)
    env.draws(monkeypatch, existing.id, "20260101-000000-0002")

    with env.store.hold_run(existing):
        new = env.operate(operation, source)

    assert new.id == "20260101-000000-0002"
    assert env.record(existing) == before


@pytest.mark.parametrize("operation", OPERATIONS)
def test_a_new_run_whose_id_belongs_to_a_run_of_another_project_leaves_that_run_and_no_stray_folder(
    env: Env, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    source = env.start()
    foreign = env.start(env.other_project())
    before = env.record(foreign)
    folders = env.run_folders("demo")
    env.draws(monkeypatch, foreign.id, "20260101-000000-0003")

    new = env.operate(operation, source)

    assert new.id == "20260101-000000-0003"
    assert new.project == "demo"
    assert env.record(foreign) == before
    assert env.run_folders("other") == [foreign.id]
    assert env.run_folders("demo") == sorted([*folders, new.id])


@pytest.mark.parametrize("operation", OPERATIONS)
def test_when_every_attempt_draws_a_taken_id_the_command_fails_and_changes_nothing(
    env: Env, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    existing = env.start()
    foreign = env.start(env.other_project())
    before = {run.id: env.record(run) for run in (existing, foreign)}
    folders = {name: env.run_folders(name) for name in ("demo", "other")}
    statuses = env.statuses()
    drawn = env.always_draws(monkeypatch, foreign.id)

    with pytest.raises(errors.RunIdTakenError, match=foreign.id):
        env.operate(operation, existing)

    assert 1 < len(drawn) <= 10
    assert {run.id: env.record(run) for run in (existing, foreign)} == before
    assert {name: env.run_folders(name) for name in ("demo", "other")} == folders
    assert env.statuses() == statuses
    assert RunStatus.RUNNING not in statuses.values()


def test_the_error_of_a_taken_id_is_one_the_commands_already_report(env: Env) -> None:
    assert issubclass(errors.RunIdTakenError, RunNotResumableError)


def test_the_store_refuses_to_create_a_run_whose_id_exists(env: Env) -> None:
    existing = env.start()
    before = env.record(existing)
    clash = Run(
        id=existing.id,
        project="demo",
        flow_name="other",
        flow_sha256="0" * 64,
        source_snapshot=existing.source_snapshot,
        note="a clash",
        status=RunStatus.RUNNING,
        started_at=existing.started_at,
    )

    with pytest.raises(errors.RunIdTakenError, match=existing.id):
        env.store.create_run(clash)

    assert env.record(existing) == before


def test_the_store_removes_the_folder_it_held_for_a_refused_run_of_another_project(
    env: Env,
) -> None:
    foreign = env.start(env.other_project())
    clash = Run(
        id=foreign.id,
        project="demo",
        flow_name="demo",
        flow_sha256="0" * 64,
        source_snapshot=env.project.source_snapshot,
        status=RunStatus.RUNNING,
        started_at=foreign.started_at,
    )

    with pytest.raises(errors.RunIdTakenError), env.store.hold_run(clash):
        env.store.create_run(clash)

    assert env.run_folders("demo") == []
    assert env.store.get_run(foreign.id).project == "other"


def test_the_store_creates_a_run_with_a_free_id_and_save_run_still_updates_it(env: Env) -> None:
    existing = env.start()
    fresh = Run(
        id="20260101-000000-0004",
        project="demo",
        flow_name="demo",
        flow_sha256="0" * 64,
        source_snapshot=existing.source_snapshot,
        status=RunStatus.RUNNING,
        started_at=existing.started_at,
    )

    with env.store.hold_run(fresh):
        env.store.create_run(fresh)
        assert env.store.get_run(fresh.id) == fresh
        finished = replace(fresh, status=RunStatus.FAILED, stop_reason="stopped")
        env.store.save_run(finished)

    assert env.store.get_run(fresh.id).status is RunStatus.FAILED
    assert env.store.get_run(fresh.id).stop_reason == "stopped"
    assert env.store.get_run(existing.id) == existing


def test_a_new_run_whose_folder_goes_away_while_it_is_being_held_draws_another_id(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    existing = env.start()
    drawn = env.draws(monkeypatch, "20260101-000000-0005", "20260101-000000-0006")
    hold = LocalRunStore.hold_run

    def losing_the_first_folder(self: LocalRunStore, run: Run) -> AbstractContextManager[None]:
        if run.id == "20260101-000000-0005":
            raise FileNotFoundError(2, "No such file or directory")
        return hold(self, run)

    monkeypatch.setattr(LocalRunStore, "hold_run", losing_the_first_folder)

    new = env.operate("start", existing)

    assert drawn == ["20260101-000000-0005", "20260101-000000-0006"]
    assert new.id == "20260101-000000-0006"
    assert new.status is RunStatus.SUCCEEDED


def test_the_store_calls_an_id_taken_when_the_run_that_had_it_is_deleted_right_after(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    existing = env.start()
    connect = LocalRunStore._connect
    opened: list[int] = []

    @contextmanager
    def deleting_before_the_second_look(self: LocalRunStore) -> Iterator[Any]:
        opened.append(1)
        if len(opened) == 2:
            with connect(self) as conn:
                conn.execute("DELETE FROM node_runs WHERE run_id = ?", (existing.id,))
                conn.execute("DELETE FROM runs WHERE id = ?", (existing.id,))
        with connect(self) as conn:
            yield conn

    monkeypatch.setattr(LocalRunStore, "_connect", deleting_before_the_second_look)

    with pytest.raises(errors.RunIdTakenError, match=existing.id):
        env.store.create_run(replace(existing, note="a clash"))
