import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from demo import write_flow
from fakes import FakeProvider, ScriptedChatModel, chat_for, provider_for
from muninn.adapters.run_store import LocalRunStore
from muninn.adapters.spend_book import LocalSpendBook
from muninn.cli import bench_scan
from muninn.cli.app import app
from muninn.core.flow import Flow, flow_digest, load_flow
from muninn.core.models import Billing, Run, RunStatus
from muninn.flow.runner import Engine

STALLED_RERUN = Path(__file__).parent.parent / "stalled_rerun.py"
WAIT_SECONDS = 30

runner = CliRunner()


def bench(model: ScriptedChatModel, command: str, *arguments: str) -> Result:
    return runner.invoke(
        app,
        ["bench", command, *arguments],
        obj={"model_provider": provider_for(model)},
        env={"COLUMNS": "200"},
    )


def scan_base(
    data_root: Path, flow: Path, model: ScriptedChatModel, *cases: str, runs: int = 2
) -> None:
    result = bench(
        model,
        "scan",
        *cases,
        "--label",
        "base",
        "--runs",
        str(runs),
        "--flow",
        str(flow),
        "--data-root",
        str(data_root),
    )
    assert result.exit_code == 0, result.output


def rerun(
    data_root: Path, flow: Path, model: ScriptedChatModel, *arguments: str, node: str = "report"
) -> Result:
    return bench(
        model,
        "rerun",
        *arguments,
        "--label",
        "base",
        "--from",
        node,
        "--as",
        "new",
        "--flow",
        str(flow),
        "--data-root",
        str(data_root),
    )


def change_report_prompt(flow: Path) -> None:
    (flow.parent / "prompts" / "report.md").write_text("REPORT2", encoding="utf-8")


@pytest.fixture
def sources(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []
    original = Engine.rerun

    def spy(self: Engine, source_run_id: str, *args: object, **kwargs: object) -> Run:
        asked.append(source_run_id)
        return original(self, source_run_id, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Engine, "rerun", spy)
    return asked


def test_every_base_run_gets_a_partner_and_a_second_invocation_does_nothing(
    store: LocalRunStore,
    two_cases: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    sources: list[str],
) -> None:
    scan_base(two_cases, flow, model)
    base = [run.id for run in store.list_runs()]
    change_report_prompt(flow)
    model.calls.clear()

    first = rerun(two_cases, flow, model)

    assert first.exit_code == 0, first.output
    assert sources == base
    new = [run for run in store.list_runs() if run.note == "new"]
    assert [run.project for run in new] == ["fakeshop", "other"] * 2
    assert [run.status for run in new] == [RunStatus.SUCCEEDED] * 4
    assert len(re.findall(r"rerun\s+│ succeeded", first.output)) == 4
    assert re.search(r"fakeshop\s+│ 2/2", first.output)
    assert re.search(r"other\s+│ 2/2", first.output)
    calls = len(model.calls)

    second = rerun(two_cases, flow, model)

    assert second.exit_code == 0, second.output
    assert len(model.calls) == calls
    assert len(store.list_runs()) == 8
    assert len(sources) == 4
    assert len(re.findall(r"already scanned\s+│ skipped", second.output)) == 4
    assert fetches == ["fakeshop", "other"]


def test_a_rerun_does_not_fail_while_another_process_reads_the_same_base_run(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    muninn_home: Path,
    tmp_path: Path,
) -> None:
    scan_base(data_root, flow, model, runs=1)
    [base] = store.list_runs()
    change_report_prompt(flow)
    ready = tmp_path / "ready"
    command = [
        sys.executable,
        str(STALLED_RERUN),
        str(muninn_home),
        str(flow),
        base.id,
        "report",
        str(ready),
    ]
    process = subprocess.Popen(command)  # noqa: S603
    try:
        deadline = time.monotonic() + WAIT_SECONDS
        while not ready.exists():
            assert time.monotonic() < deadline, "timed out"
            time.sleep(0.05)

        result = rerun(data_root, flow, model)
    finally:
        process.kill()
        process.wait()

    assert "is in progress in another process" not in result.output
    assert result.exit_code == 0, result.output
    new = [run for run in store.list_runs() if run.note == "new"]
    assert [run.status for run in new] == [RunStatus.SUCCEEDED]


def test_the_rerun_uses_the_changed_prompt_and_does_not_call_earlier_nodes(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    scan_base(data_root, flow, model, runs=1)
    change_report_prompt(flow)
    model.calls.clear()

    result = rerun(data_root, flow, model)

    assert result.exit_code == 0, result.output
    assert set(model.calls) == {"REPORT2"}
    [_, new] = store.list_runs("fakeshop")
    assert store.read_node_result(new.id, "report") == {
        "schema": "summary/1",
        "text": "1 endpoint reviewed",
    }
    assert [node.node_id for node in store.list_node_runs(new.id)] == ["list", "auth", "report"]


def test_a_failed_partner_is_resumed_before_a_new_rerun_starts(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    sources: list[str],
) -> None:
    scan_base(data_root, flow, model)
    first_base, second_base = [run.id for run in store.list_runs()]
    change_report_prompt(flow)
    model.failing.add("REPORT2")
    failed = rerun(data_root, flow, model)
    [broken] = [run for run in store.list_runs() if run.note == "new"]
    model.failing.clear()

    resumed = rerun(data_root, flow, model)

    assert failed.exit_code == 1
    assert broken.status is RunStatus.FAILED
    assert resumed.exit_code == 0, resumed.output
    new = [run for run in store.list_runs() if run.note == "new"]
    assert [run.status for run in new] == [RunStatus.SUCCEEDED] * 2
    assert new[0].id == broken.id
    assert sources == [first_base, second_base]
    assert re.search(rf"{broken.id}\s+│ resumed\s+│ succeeded", resumed.output)
    assert re.search(r"rerun\s+│ succeeded", resumed.output)


def test_a_usage_limit_during_a_rerun_waits_and_resumes_the_same_run(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scan_base(data_root, flow, model, runs=1)
    change_report_prompt(flow)
    model.limited.add("REPORT2")
    slept: list[float] = []

    def lift_limit(seconds: float) -> None:
        slept.append(seconds)
        model.limited.clear()

    monkeypatch.setattr(bench_scan, "sleep", lift_limit)

    result = rerun(data_root, flow, model)

    assert result.exit_code == 0, result.output
    assert slept == [20 * 60]
    assert "waiting 20 minutes (1/12)" in result.output
    new = [run for run in store.list_runs() if run.note == "new"]
    assert [run.status for run in new] == [RunStatus.SUCCEEDED]


def test_a_case_without_a_project_or_base_runs_is_noted_and_skipped(
    store: LocalRunStore,
    two_cases: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    sources: list[str],
) -> None:
    scan_base(two_cases, flow, model, "fakeshop")
    change_report_prompt(flow)

    missing = rerun(two_cases, flow, model)

    assert missing.exit_code == 0, missing.output
    assert "case other: no project, nothing to rerun" in missing.output
    assert re.search(r"other\s+│ -\s+│ -\s+│ no project", missing.output)
    assert [project.name for project in store.list_projects()] == ["fakeshop"]
    assert fetches == ["fakeshop"]
    assert len(sources) == 2

    labeled = bench(
        model,
        "scan",
        "other",
        "--label",
        "else",
        "--flow",
        str(flow),
        "--data-root",
        str(two_cases),
    )
    other = rerun(two_cases, flow, model)

    assert labeled.exit_code == 0, labeled.output
    assert other.exit_code == 0, other.output
    assert "case other: no succeeded run labeled 'base'" in other.output
    assert re.search(r"other\s+│ -\s+│ -\s+│ no base runs", other.output)
    assert [run.project for run in store.list_runs() if run.note == "new"] == ["fakeshop"] * 2


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--from", "nope", "--as", "new", "--label", "base"], "has no node 'nope'"),
        (["--from", "report", "--as", "base", "--label", "base"], "--as must differ"),
        (["--from", "report", "--as", "", "--label", "base"], "--as must not be empty"),
        (["--from", "report", "--as", "new", "--label", " "], "--label must not be empty"),
    ],
)
def test_a_bad_request_is_rejected_before_any_run_starts(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    arguments: list[str],
    message: str,
) -> None:
    scan_base(data_root, flow, model, runs=1)
    model.calls.clear()

    result = bench(model, "rerun", *arguments, "--flow", str(flow), "--data-root", str(data_root))

    assert result.exit_code == 1
    assert message in result.output
    assert model.calls == []
    assert len(store.list_runs()) == 1


def test_a_missing_label_is_a_usage_error(
    data_root: Path, flow: Path, model: ScriptedChatModel
) -> None:
    result = bench(model, "rerun", "--from", "report", "--as", "new", "--data-root", str(data_root))

    assert result.exit_code == 2


def test_a_rerun_says_how_the_flow_differs_from_the_flow_of_the_base_runs(
    store: LocalRunStore,
    two_cases: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    scan_base(two_cases, flow, model)
    change_report_prompt(flow)

    result = rerun(two_cases, flow, model)

    assert result.exit_code == 0, result.output
    assert "report: prompt changed (4 of 4 source runs)" in result.output
    assert "REPORT2" not in result.output


def test_a_rerun_with_an_unchanged_flow_says_nothing_about_differences(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    scan_base(data_root, flow, model, runs=1)

    result = rerun(data_root, flow, model)

    assert result.exit_code == 0, result.output
    assert "differs" not in result.output


def test_a_rerun_label_that_holds_a_run_of_another_flow_version_fails_before_any_run_starts(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    scan_base(data_root, flow, model, runs=1)
    change_report_prompt(flow)
    rerun(data_root, flow, model)
    (flow.parent / "prompts" / "report.md").write_text("REPORT3", encoding="utf-8")
    model.calls.clear()

    result = rerun(data_root, flow, model)

    assert result.exit_code == 1
    assert "label 'new' holds runs of another version of flow 'demo': fakeshop" in result.output
    assert model.calls == []
    assert len(store.list_runs()) == 2


def add_tool_to_list_node(flow: Path) -> None:
    flow.write_text(
        flow.read_text(encoding="utf-8").replace(
            "tools: [list_files, read_file]", "tools: [list_files, read_file, grep]"
        ),
        encoding="utf-8",
    )


def test_a_rerun_records_the_flow_that_produced_it_and_lists_the_changes_it_did_not_apply(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    scan_base(data_root, flow, model, runs=1)
    change_report_prompt(flow)
    add_tool_to_list_node(flow)

    result = rerun(data_root, flow, model)

    assert result.exit_code == 0, result.output
    [new] = [run for run in store.list_runs() if run.note == "new"]
    stored = Flow.model_validate_json(store.read_flow(new.id))
    assert stored.agent_nodes[0].tools == ["list_files", "read_file"]
    assert stored.agent_nodes[2].prompt == "REPORT2"
    assert new.flow_sha256 != flow_digest(load_flow(flow))
    applied = result.output.index("report: prompt changed")
    refused = result.output.index("Not applied, because the nodes before 'report' keep")
    assert applied < refused < result.output.index("list: tools list_files, read_file ->")


def test_a_scan_without_a_label_does_not_call_a_case_whose_runs_came_from_a_rerun_of_another_flow(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    scan_base(data_root, flow, model, runs=1)
    change_report_prompt(flow)
    add_tool_to_list_node(flow)
    rerun(data_root, flow, model)
    calls = len(model.calls)

    result = bench(
        model, "scan", "--flow", str(flow), "--data-root", str(data_root), "--set", "dev"
    )

    assert result.exit_code == 0, result.output
    assert len(model.calls) == calls
    assert len(store.list_runs()) == 2
    assert re.search(r"only runs of another flow version\s+│ skipped", result.output)


def test_a_second_rerun_does_nothing_even_when_an_earlier_node_differs_from_the_base_runs(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    scan_base(data_root, flow, model)
    change_report_prompt(flow)
    add_tool_to_list_node(flow)
    first = rerun(data_root, flow, model)
    calls = len(model.calls)

    second = rerun(data_root, flow, model)

    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    assert len(model.calls) == calls
    assert len(store.list_runs()) == 4
    assert len(re.findall(r"already scanned\s+│ skipped", second.output)) == 2


def test_a_rerun_with_a_repeat_the_flow_cannot_use_fails_before_any_run(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    scan_base(data_root, flow, model, runs=1)
    model.calls.clear()

    result = rerun(data_root, flow, model, "--repeat", "2")

    assert result.exit_code == 1
    assert "error: --repeat needs a node whose results can be merged" in result.output
    assert model.calls == []
    assert len(store.list_runs()) == 1


def test_the_spending_cap_stops_a_rerun_batch_at_the_first_run_it_stops_without_waiting(
    store: LocalRunStore,
    two_cases: Path,
    tmp_path: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    sleeps: list[float],
    muninn_home: Path,
) -> None:
    flow = write_flow(tmp_path / "api-flow", "openai:scripted")
    provider = FakeProvider(chat_for(model, Billing.API), providers=frozenset({"openai"}))

    def api_bench(*arguments: str) -> Result:
        return runner.invoke(
            app,
            ["bench", *arguments, "--flow", str(flow), "--data-root", str(two_cases)],
            obj={"model_provider": provider},
            env={"COLUMNS": "200"},
        )

    based = api_bench("scan", "--label", "base", "--runs", "2")
    assert based.exit_code == 0, based.output
    book = LocalSpendBook(muninn_home)
    book.set_cap("openai", book.spent("openai"))
    change_report_prompt(flow)

    result = api_bench("rerun", "--label", "base", "--from", "report", "--as", "new")

    assert result.exit_code == 1, result.output
    assert sleeps == [], "a run stopped by the cap is not waited on as a usage limit"
    new = [run for run in store.list_runs() if run.note == "new"]
    assert [run.status for run in new] == [RunStatus.STOPPED], "the batch stops at the first"
    assert "muninn spend cap openai" in result.stderr
