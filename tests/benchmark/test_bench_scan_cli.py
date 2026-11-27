import re
import shutil
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from typer.testing import CliRunner, Result

from benchmarks.scoring.sources import FetchedSource, SourceFetchError
from demo import write_flow
from fakes import FakeProvider, ScriptedChatModel, chat_for, provider_for
from muninn.adapters.run_store import LocalRunStore
from muninn.adapters.spend_book import LocalSpendBook
from muninn.cli import bench_scan
from muninn.cli.app import app
from muninn.cli.run import open_engine
from muninn.core.flow import Flow
from muninn.core.models import Billing, Run, RunStatus

runner = CliRunner()

SECRET_URL = "https://example.invalid/secret-org/secret-repo.git"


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


def test_a_label_and_a_run_count_converge_to_that_many_succeeded_runs(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    first = scan(data_root, flow, model, "--label", "v1", "--runs", "3")
    calls = len(model.calls)

    second = scan(data_root, flow, model, "--label", "v1", "--runs", "3")

    runs = store.list_runs("fakeshop")
    assert first.exit_code == 0, first.output
    assert [run.status for run in runs] == [RunStatus.SUCCEEDED] * 3
    assert {run.note for run in runs} == {"v1"}
    assert re.search(r"fakeshop\s+│ 3/3", first.output)
    assert second.exit_code == 0, second.output
    assert len(store.list_runs()) == 3
    assert len(model.calls) == calls
    assert len(re.findall(r"already scanned\s+│ skipped", second.output)) == 3
    for run in runs:
        assert run.id in second.output


def test_a_label_without_a_run_count_makes_one_labeled_run(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    scan(data_root, flow, model, "--label", "v1")
    calls = len(model.calls)

    again = scan(data_root, flow, model, "--label", "v1")

    [run] = store.list_runs()
    assert run.note == "v1"
    assert again.exit_code == 0, again.output
    assert len(model.calls) == calls
    assert re.search(r"fakeshop\s+│ 1/1", again.output)


def test_a_labeled_scan_counts_only_runs_with_that_label(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    scan(data_root, flow, model)
    scan(data_root, flow, model, "--label", "other")

    result = scan(data_root, flow, model, "--label", "v1")

    assert result.exit_code == 0, result.output
    assert [run.note for run in store.list_runs()] == [None, "other", "v1"]
    assert re.search(r"started\s+│ succeeded", result.output)


def test_passes_go_round_the_cases_before_any_case_gets_a_second_run(
    store: LocalRunStore,
    two_cases: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    result = scan(two_cases, flow, model, "--label", "v1", "--runs", "2")

    assert result.exit_code == 0, result.output
    assert [run.project for run in store.list_runs()] == ["fakeshop", "other"] * 2
    assert fetches == ["fakeshop", "other"]
    assert re.search(r"fakeshop\s+│ 2/2", result.output)
    assert re.search(r"other\s+│ 2/2", result.output)


def test_a_failed_labeled_run_is_resumed_before_new_runs_start(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    model.failing.add("AUTH")
    failed = scan(data_root, flow, model, "--label", "v1", "--runs", "2")
    [broken] = store.list_runs()
    model.failing.clear()

    resumed = scan(data_root, flow, model, "--label", "v1", "--runs", "2")

    assert failed.exit_code == 1
    assert broken.status is RunStatus.FAILED
    assert resumed.exit_code == 0, resumed.output
    runs = store.list_runs()
    assert [run.status for run in runs] == [RunStatus.SUCCEEDED] * 2
    assert runs[0].id == broken.id
    assert re.search(rf"{broken.id}\s+│ resumed\s+│ succeeded", resumed.output)
    assert re.search(r"started\s+│ succeeded", resumed.output)


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--label", "v1", "--runs", "2", "--again"], "--again and --runs cannot be used together"),
        (["--runs", "2"], "--runs needs --label"),
    ],
)
def test_a_run_count_that_conflicts_is_rejected_before_anything_starts(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    arguments: list[str],
    message: str,
) -> None:
    result = scan(data_root, flow, model, *arguments)

    assert result.exit_code == 1
    assert message in result.output
    assert fetches == []
    assert store.list_projects() == []


def test_a_label_with_enough_runs_does_not_resume_its_failed_run(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    scan(data_root, flow, model, "--label", "v1", "--runs", "2")
    model.failing.add("AUTH")
    scan(data_root, flow, model, "--label", "v1", "--runs", "3")
    model.failing.clear()
    calls = len(model.calls)

    result = scan(data_root, flow, model, "--label", "v1", "--runs", "2")

    assert result.exit_code == 0, result.output
    assert len(model.calls) == calls
    assert store.list_runs()[-1].status is RunStatus.FAILED


def change_report_prompt(flow: Path) -> None:
    (flow.parent / "prompts" / "report.md").write_text("REPORT2", encoding="utf-8")


def test_a_case_scanned_with_another_flow_version_is_skipped_and_says_so(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    scan(data_root, flow, model)
    change_report_prompt(flow)
    calls = len(model.calls)

    result = scan(data_root, flow, model)

    assert result.exit_code == 0, result.output
    assert len(store.list_runs()) == 1
    assert len(model.calls) == calls
    assert re.search(r"only runs of another flow version\s+│ skipped", result.output)
    assert "already scanned" not in result.output
    assert "1 case has only runs of another flow version and was skipped" in result.output
    assert "--again" in result.output


def test_again_scans_a_case_scanned_with_another_flow_version(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    scan(data_root, flow, model)
    change_report_prompt(flow)

    result = scan(data_root, flow, model, "--again")

    assert result.exit_code == 0, result.output
    assert len(store.list_runs()) == 2
    assert re.search(r"started\s+│ succeeded", result.output)
    assert "another flow version" not in result.output


def test_a_case_with_a_current_run_among_older_ones_is_already_scanned(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    scan(data_root, flow, model)
    change_report_prompt(flow)
    scan(data_root, flow, model, "--again")
    calls = len(model.calls)

    result = scan(data_root, flow, model)

    assert result.exit_code == 0, result.output
    assert len(model.calls) == calls
    assert re.search(r"already scanned\s+│ skipped", result.output)
    assert "another flow version" not in result.output


def test_a_label_that_holds_a_run_of_another_flow_version_fails_before_any_run_starts(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    scan(data_root, flow, model, "--label", "v1")
    change_report_prompt(flow)
    calls = len(model.calls)

    result = scan(data_root, flow, model, "--label", "v1", "--runs", "2")

    assert result.exit_code == 1
    assert "label 'v1' holds runs of another version of flow 'demo': fakeshop" in result.output
    assert "another label" in result.output
    assert "--flow" in result.output
    assert len(model.calls) == calls
    assert len(store.list_runs()) == 1


def add_run_of_another_version(store: LocalRunStore, project: str, label: str | None) -> None:
    store.save_run(
        Run(
            id="20200101-000000-aaaa",
            project=project,
            flow_name="demo",
            flow_sha256="0" * 64,
            source_snapshot="snapshot",
            note=label,
            status=RunStatus.SUCCEEDED,
            started_at=datetime(2020, 1, 1, tzinfo=UTC),
        )
    )


def before_first_call(model: ScriptedChatModel, effect: Callable[[], None]) -> ScriptedChatModel:
    pending = [effect]

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        while pending:
            pending.pop()()
        return model.respond(messages)

    return ScriptedChatModel(respond=respond, answer=model.answer)


def test_a_label_that_holds_a_run_of_another_version_in_a_case_not_chosen_stops_the_command(
    store: LocalRunStore,
    two_cases: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    scan(two_cases, flow, model, "fakeshop", "--label", "v1")
    change_report_prompt(flow)
    calls = len(model.calls)

    result = scan(two_cases, flow, model, "other", "--label", "v1")

    assert result.exit_code == 1
    assert "label 'v1' holds runs of another version of flow 'demo': fakeshop" in result.output
    assert len(model.calls) == calls
    assert len(store.list_runs()) == 1


def test_a_label_that_gains_a_run_of_another_version_stops_the_command_before_its_next_start(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    racing = before_first_call(model, lambda: add_run_of_another_version(store, "fakeshop", "v1"))

    result = scan(data_root, flow, racing, "--label", "v1", "--runs", "2")

    assert result.exit_code == 1
    assert "label 'v1' holds runs of another version of flow 'demo': fakeshop" in result.output
    assert len(store.list_runs()) == 2


@pytest.mark.parametrize("stop", ["failing", "limited"])
def test_a_scan_without_a_label_does_not_resume_a_run_of_another_flow_version(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    sleeps: list[float],
    stop: str,
) -> None:
    getattr(model, stop).add("AUTH")
    scan(data_root, flow, model)
    getattr(model, stop).clear()
    change_report_prompt(flow)
    calls = len(model.calls)
    [unfinished] = store.list_runs()

    result = scan(data_root, flow, model)

    assert result.exit_code == 0, result.output
    assert len(model.calls) == calls
    assert store.list_runs() == [unfinished]
    assert unfinished.status is not RunStatus.SUCCEEDED
    assert re.search(r"only runs of another flow version\s+│ skipped", result.output)
    assert "1 case has only runs of another flow version and was skipped" in result.output


def findings_flow(directory: Path, repeat: int) -> Path:
    (directory / "prompts").mkdir(parents=True)
    (directory / "prompts" / "vulnerabilities.md").write_text("VULNERABILITIES", encoding="utf-8")
    path = directory / "flow.yaml"
    path.write_text(
        "name: repeating\nmodel: codex:scripted\nnodes:\n"
        "  - id: vulnerabilities\n    kind: agent\n    prompt: prompts/vulnerabilities.md\n"
        f"    output: findings\n    repeat: {repeat}\n",
        encoding="utf-8",
    )
    return path


def findings_model() -> ScriptedChatModel:
    return ScriptedChatModel(
        respond=lambda messages: AIMessage(content="Looked."),
        answer=lambda messages: {"findings": []},
    )


def test_a_scan_with_repeat_is_another_flow_version_than_the_flow_file(
    store: LocalRunStore, data_root: Path, tmp_path: Path, fetches: list[str]
) -> None:
    flow = findings_flow(tmp_path / "repeating", 2)
    model = findings_model()
    scan(data_root, flow, model)
    calls = len(model.calls)

    other = scan(data_root, flow, model, "--repeat", "1")
    same = scan(data_root, flow, model, "--repeat", "2")

    assert re.search(r"only runs of another flow version\s+│ skipped", other.output)
    assert re.search(r"already scanned\s+│ skipped", same.output)
    assert len(model.calls) == calls
    assert len(store.list_runs()) == 1


def test_a_scan_with_repeat_runs_and_stores_that_many_passes(
    store: LocalRunStore, data_root: Path, tmp_path: Path, fetches: list[str]
) -> None:
    model = findings_model()

    result = scan(data_root, findings_flow(tmp_path / "repeating", 1), model, "--repeat", "3")

    assert result.exit_code == 0, result.output
    assert model.calls.count("VULNERABILITIES") == 6
    [run] = store.list_runs()
    assert Flow.model_validate_json(store.read_flow(run.id)).agent_nodes[0].repeat == 3


def test_a_scan_with_a_repeat_the_flow_cannot_use_fails_before_any_run(
    store: LocalRunStore, data_root: Path, flow: Path, model: ScriptedChatModel
) -> None:
    result = scan(data_root, flow, model, "--repeat", "2")

    assert result.exit_code == 1
    assert "error: --repeat needs a node whose results can be merged" in result.output
    assert model.calls == []
    assert store.list_runs() == []


def test_the_spending_cap_stops_the_batch_at_the_first_run_it_stops_without_waiting(
    store: LocalRunStore,
    two_cases: Path,
    tmp_path: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    sleeps: list[float],
    muninn_home: Path,
) -> None:
    flow = write_flow(tmp_path / "api-flow", "openai:scripted")
    LocalSpendBook(muninn_home).set_cap("openai", 0.00013)
    provider = FakeProvider(chat_for(model, Billing.API), providers=frozenset({"openai"}))

    result = runner.invoke(
        app,
        ["bench", "scan", "--set", "dev", "--flow", str(flow), "--data-root", str(two_cases)],
        obj={"model_provider": provider},
        env={"COLUMNS": "200"},
    )

    assert result.exit_code == 1, result.output
    assert sleeps == [], "a run stopped by the cap is not waited on as a usage limit"
    [run] = store.list_runs()
    assert run.project == "fakeshop"
    assert run.status is RunStatus.STOPPED
    assert run.stop_reason == "spending cap of $0.00013 for openai reached ($0.00024 spent)"
    assert fetches == ["fakeshop"], "the second case is not started"
    assert "spending cap of $0.00013 for openai reached" in result.stderr
    assert "muninn spend cap openai" in result.stderr
    assert re.search(r"started\s+│ stopped", result.output)


def test_a_spending_cap_that_stops_the_last_allowed_resume_is_named(
    store: LocalRunStore,
    data_root: Path,
    tmp_path: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    monkeypatch: pytest.MonkeyPatch,
    muninn_home: Path,
) -> None:
    flow = write_flow(tmp_path / "api-flow", "openai:scripted")
    provider = FakeProvider(chat_for(model, Billing.API), providers=frozenset({"openai"}))
    model.limited.add("AUTH")
    slept: list[float] = []

    def wait(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 12:
            model.limited.clear()
            LocalSpendBook(muninn_home).set_cap("openai", 0.00001)

    monkeypatch.setattr(bench_scan, "sleep", wait)

    result = runner.invoke(
        app,
        ["bench", "scan", "--set", "dev", "--flow", str(flow), "--data-root", str(data_root)],
        obj={"model_provider": provider},
        env={"COLUMNS": "200"},
    )

    assert result.exit_code == 1, result.output
    assert len(slept) == 12
    [run] = store.list_runs()
    assert run.status is RunStatus.STOPPED
    assert (run.stop_reason or "").startswith("spending cap of $0.00001 for openai reached")
    assert "The scan stops here. Raise the cap with `muninn spend cap openai <dollars>`" in (
        result.stderr
    )
