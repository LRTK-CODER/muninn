import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from typer.testing import CliRunner

from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import provider_for
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core.errors import RunInProgressError
from muninn.core.flow import load_flow
from muninn.core.models import NodeStatus, RunStatus
from muninn.core.results import RESULT_SCHEMAS
from muninn.flow.runner import Engine
from sample_prices import sample_prices

STUCK_RUN = Path(__file__).parent.parent / "stuck_run.py"
STALLED_RERUN = Path(__file__).parent.parent / "stalled_rerun.py"
WAIT_SECONDS = 30

runner = CliRunner()


@dataclass
class Stuck:
    home: Path
    store: LocalRunStore
    run_id: str
    flow_path: Path
    process: subprocess.Popen[bytes]

    def kill(self) -> None:
        self.process.send_signal(signal.SIGKILL)
        self.process.wait()


def wait_until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def spawn(home: Path, flow_path: Path, *arguments: str) -> subprocess.Popen[bytes]:
    command = [sys.executable, str(STUCK_RUN), str(home), str(flow_path), *arguments]
    return subprocess.Popen(command)  # noqa: S603


@pytest.fixture(autouse=True)
def _demo_schemas(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, schema in SCHEMAS.items():
        monkeypatch.setitem(RESULT_SCHEMAS, name, schema)


@pytest.fixture
def stuck(muninn_home: Path, tmp_path: Path) -> Iterator[Stuck]:
    store = LocalRunStore(muninn_home)
    create_project(store, tmp_path)
    flow_path = write_flow(tmp_path / "flow")
    process = spawn(muninn_home, flow_path)
    try:
        wait_until(
            lambda: any(
                node.status is NodeStatus.RUNNING
                for run in store.list_runs()
                for node in store.list_node_runs(run.id)
            )
        )
        [run] = store.list_runs()
        yield Stuck(muninn_home, store, run.id, flow_path, process)
    finally:
        process.kill()
        process.wait()


def resume(stuck: Stuck) -> RunStatus:
    with open_checkpointer(stuck.home) as saver:
        engine = Engine(
            stuck.store, provider_for(demo_model()), saver, SCHEMAS, prices=sample_prices()
        )
        return engine.resume(stuck.run_id).status


def test_a_run_that_another_process_is_executing_cannot_be_resumed(stuck: Stuck) -> None:
    with pytest.raises(
        RunInProgressError, match=f"run {stuck.run_id} is in progress in another process"
    ):
        resume(stuck)

    assert stuck.store.get_run(stuck.run_id).status is RunStatus.RUNNING


def test_a_run_whose_process_was_killed_is_stale_and_can_be_resumed(stuck: Stuck) -> None:
    stuck.kill()

    assert stuck.store.get_run(stuck.run_id).status is RunStatus.RUNNING
    assert resume(stuck) is RunStatus.SUCCEEDED
    assert stuck.store.get_run(stuck.run_id).status is RunStatus.SUCCEEDED


def test_two_processes_cannot_resume_the_same_stale_run_at_once(stuck: Stuck) -> None:
    stuck.kill()
    first = spawn(stuck.home, stuck.flow_path, stuck.run_id)
    try:
        run = stuck.store.get_run(stuck.run_id)
        wait_until(lambda: stuck.store.is_run_held(run))

        with pytest.raises(RunInProgressError):
            resume(stuck)
    finally:
        first.kill()
        first.wait()

    assert resume(stuck) is RunStatus.SUCCEEDED


def test_the_cli_refuses_to_resume_a_run_that_is_live(stuck: Stuck) -> None:
    result = runner.invoke(app, ["run", "resume", stuck.run_id])

    assert result.exit_code == 1
    assert f"run {stuck.run_id} is in progress in another process" in result.output


def test_run_list_and_show_mark_only_a_dead_runs_status_as_stale(stuck: Stuck) -> None:
    live = runner.invoke(app, ["run", "show", stuck.run_id])
    assert f"Run {stuck.run_id}: running\n" in live.output
    assert "stale" not in runner.invoke(app, ["run", "list"]).output

    stuck.kill()

    dead = runner.invoke(app, ["run", "show", stuck.run_id])
    assert f"Run {stuck.run_id}: running (stale)" in dead.output
    assert "running (stale)" in runner.invoke(app, ["run", "list"]).output


def test_a_finished_run_can_be_rerun_while_another_process_reads_it(
    muninn_home: Path, tmp_path: Path
) -> None:
    store = LocalRunStore(muninn_home)
    project = create_project(store, tmp_path)
    flow_path = write_flow(tmp_path / "flow")
    ready = tmp_path / "ready"
    with open_checkpointer(muninn_home) as saver:
        engine = Engine(store, provider_for(demo_model()), saver, SCHEMAS, prices=sample_prices())
        source = engine.start(project, load_flow(flow_path, SCHEMAS))
        assert source.status is RunStatus.SUCCEEDED
        command = [
            sys.executable,
            str(STALLED_RERUN),
            str(muninn_home),
            str(flow_path),
            source.id,
            "report",
            str(ready),
        ]
        process = subprocess.Popen(command)  # noqa: S603
        try:
            wait_until(ready.exists)

            rerun = engine.rerun(source.id, load_flow(flow_path, SCHEMAS), "report")
        finally:
            process.kill()
            process.wait()

    assert rerun.status is RunStatus.SUCCEEDED
