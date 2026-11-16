import re
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from benchmarks.scoring.sources import FetchedSource, SourceFetchError
from demo import SCHEMAS, demo_model, write_flow, write_source
from fakes import ScriptedChatModel, provider_for
from muninn.adapters.run_store import LocalRunStore
from muninn.cli import bench_scan
from muninn.cli.app import app
from muninn.cli.run import open_engine
from muninn.core.models import RunStatus
from muninn.core.results import RESULT_SCHEMAS

runner = CliRunner()

SECRET_URL = "https://example.invalid/secret-org/secret-repo.git"


@pytest.fixture(autouse=True)
def _demo_schemas(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, schema in SCHEMAS.items():
        monkeypatch.setitem(RESULT_SCHEMAS, name, schema)


@pytest.fixture
def store(muninn_home: Path) -> LocalRunStore:
    return LocalRunStore(muninn_home)


@pytest.fixture
def flow(tmp_path: Path) -> Path:
    return write_flow(tmp_path / "flow")


@pytest.fixture
def model() -> ScriptedChatModel:
    return demo_model()


@pytest.fixture
def fetches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    tree = write_source(tmp_path / "fetched")
    fetched: list[str] = []

    def fetch_case(case: object) -> FetchedSource:
        fetched.append(getattr(case, "id", ""))
        return FetchedSource(tree, "0" * 64)

    monkeypatch.setattr("muninn.cli.bench._fetch_case", fetch_case)
    return fetched


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr(bench_scan, "sleep", slept.append)
    return slept


def scan(
    data_root: Path, flow: Path, model: ScriptedChatModel, *arguments: str, answer_set: str = "dev"
) -> Result:
    options = ["--set", answer_set, "--flow", str(flow), "--data-root", str(data_root)]
    return runner.invoke(
        app,
        ["bench", "scan", *arguments, *options],
        obj={"model_provider": provider_for(model)},
        env={"COLUMNS": "200"},
    )


def use_holdout(tmp_path: Path, data_root: Path) -> Path:
    holdout = tmp_path / "data"
    shutil.copytree(data_root / "dev", holdout / "holdout")
    return holdout


def test_a_new_case_gets_a_project_and_a_run(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    result = scan(data_root, flow, model)

    assert result.exit_code == 0, result.output
    [project] = store.list_projects()
    [run] = store.list_runs("fakeshop")
    assert project.name == "fakeshop"
    assert run.status is RunStatus.SUCCEEDED
    assert fetches == ["fakeshop"]
    assert re.search(rf"fakeshop\s+│ {run.id}\s+│ started\s+│ succeeded", result.output)


def test_a_second_scan_skips_a_case_that_succeeded(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    scan(data_root, flow, model)
    calls = len(model.calls)

    result = scan(data_root, flow, model)

    assert result.exit_code == 0, result.output
    assert len(store.list_runs()) == 1
    assert len(model.calls) == calls
    assert fetches == ["fakeshop"]
    assert re.search(r"already scanned\s+│ skipped", result.output)


def test_again_starts_a_new_run_in_the_same_project(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    scan(data_root, flow, model)

    result = scan(data_root, flow, model, "--again")

    assert result.exit_code == 0, result.output
    assert len(store.list_projects()) == 1
    assert [run.status for run in store.list_runs()] == [RunStatus.SUCCEEDED] * 2


def test_a_usage_limit_waits_twenty_minutes_and_resumes_the_same_run(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model.limited.add("AUTH")
    slept: list[float] = []

    def lift_limit(seconds: float) -> None:
        slept.append(seconds)
        model.limited.clear()

    monkeypatch.setattr(bench_scan, "sleep", lift_limit)

    result = scan(data_root, flow, model)

    assert result.exit_code == 0, result.output
    assert slept == [20 * 60]
    assert "waiting 20 minutes (1/12)" in result.output
    [run] = store.list_runs()
    assert run.status is RunStatus.SUCCEEDED


def test_a_limit_that_never_lifts_gives_up_after_twelve_resumes(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    sleeps: list[float],
) -> None:
    model.limited.add("AUTH")

    result = scan(data_root, flow, model)

    assert result.exit_code == 1
    assert sleeps == [20 * 60] * 12
    [run] = store.list_runs()
    assert run.status is RunStatus.STOPPED
    assert re.search(r"resumed\s+│ stopped", result.output) is None
    assert re.search(r"started\s+│ stopped", result.output)


def test_a_failed_run_is_noted_then_resumed_by_the_next_scan(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    model.failing.add("AUTH")
    failed = scan(data_root, flow, model)
    model.failing.clear()

    resumed = scan(data_root, flow, model)

    assert failed.exit_code == 1
    assert re.search(r"started\s+│ failed", failed.output)
    assert resumed.exit_code == 0, resumed.output
    assert re.search(r"resumed\s+│ succeeded", resumed.output)
    [run] = store.list_runs()
    assert run.status is RunStatus.SUCCEEDED


def test_an_unknown_case_fails_before_anything_is_fetched(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    result = scan(data_root, flow, model, "nope")

    assert result.exit_code == 1
    assert "no such case in the dev set: nope" in result.output
    assert fetches == []
    assert store.list_projects() == []


@pytest.mark.parametrize("answer_set", ["dev", "holdout"])
def test_a_failed_fetch_is_reported_without_the_url_in_the_holdout_set(
    tmp_path: Path,
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    monkeypatch: pytest.MonkeyPatch,
    answer_set: str,
) -> None:
    def broken(case: object) -> FetchedSource:
        raise SourceFetchError(f"git clone {SECRET_URL} failed")

    monkeypatch.setattr("muninn.cli.bench._fetch_case", broken)
    root = use_holdout(tmp_path, data_root) if answer_set == "holdout" else data_root

    result = scan(root, flow, model, answer_set=answer_set)

    assert result.exit_code == 1
    assert "case fakeshop: could not fetch the source" in result.output
    assert (SECRET_URL in result.output) is (answer_set == "dev")
    assert "not fetched" in result.output
    assert store.list_projects() == []


def test_a_run_finished_by_another_command_during_the_wait_counts_as_succeeded(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model.limited.add("AUTH")

    def finish_elsewhere(seconds: float) -> None:
        model.limited.clear()
        [stopped] = store.list_runs()
        with open_engine(store, provider_for(model)) as engine:
            engine.resume(stopped.id)

    monkeypatch.setattr(bench_scan, "sleep", finish_elsewhere)

    result = scan(data_root, flow, model)

    assert result.exit_code == 0, result.output
    assert re.search(r"started\s+│ succeeded", result.output)
