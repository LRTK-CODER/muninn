import re
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from benchmarks.scoring.answers import Case
from benchmarks.scoring.runs import human_nodes, latest_scorable_run
from fakes import ScriptedChatModel, provider_for, text
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.cli.run import open_engine
from muninn.core.models import JsonObject, Run, RunStatus

runner = CliRunner()

QUESTION = "Why is /users/v1 marked authenticated?"
NOTICE_SAVED = "muninn saved your last structured answer"


def scan(data_root: Path, flow: Path, model: ScriptedChatModel) -> Result:
    return runner.invoke(
        app,
        ["bench", "scan", "--set", "dev", "--flow", str(flow), "--data-root", str(data_root)],
        obj={"model_provider": provider_for(model)},
        env={"COLUMNS": "200"},
    )


def scanned(store: LocalRunStore, data_root: Path, flow: Path, model: ScriptedChatModel) -> Run:
    result = scan(data_root, flow, model)
    assert result.exit_code == 0, result.output
    [run] = store.list_runs()
    assert run.status is RunStatus.SUCCEEDED
    return run


def ask(store: LocalRunStore, model: ScriptedChatModel, run: Run) -> Run:
    with open_engine(store, provider_for(model)) as engine:
        return engine.chat(run.id, "auth", QUESTION).run


@pytest.mark.parametrize("trouble", ["failing", "limited"])
def test_a_question_that_failed_or_stopped_does_not_make_the_scan_fail_again(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    sleeps: list[float],
    trouble: str,
) -> None:
    original = scanned(store, data_root, flow, model)
    getattr(model, trouble).add("AUTH")
    asked = ask(store, model, original)
    assert asked.status in (RunStatus.FAILED, RunStatus.STOPPED)
    getattr(model, trouble).clear()
    calls = len(model.calls)

    result = scan(data_root, flow, model)

    assert result.exit_code == 0, result.output
    assert re.search(r"fakeshop\s+│ \S+\s+│ already scanned\s+│ skipped", result.output)
    assert len(model.calls) == calls


def test_a_question_interrupted_before_it_is_saved_is_not_scored_instead_of_the_scan(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    fakeshop: Case,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = scanned(store, data_root, flow, model)
    append_message = LocalRunStore.append_message

    def interrupted_notice(
        self: LocalRunStore, run_id: str, node_id: str, line: JsonObject
    ) -> None:
        if NOTICE_SAVED in str(line.get("content")):
            raise KeyboardInterrupt
        append_message(self, run_id, node_id, line)

    monkeypatch.setattr(LocalRunStore, "append_message", interrupted_notice)

    asked = ask(store, model, original)

    assert asked.status is RunStatus.STOPPED
    found, skipped = latest_scorable_run(store, fakeshop)
    assert found is not None
    assert found.run.id == original.id
    [skip] = skipped
    assert skip.run_id == asked.id
    assert "'auth'" in skip.reason
    assert original.id in skip.reason


def test_a_question_that_succeeded_does_not_change_what_the_scan_reports(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    original = scanned(store, data_root, flow, model)
    before = scan(data_root, flow, model)
    model.respond = lambda messages: text("Because token_required guards it.")
    asked = ask(store, model, original)
    assert asked.status is RunStatus.SUCCEEDED
    calls = len(model.calls)

    after = scan(data_root, flow, model)

    assert after.exit_code == 0, after.output
    assert after.output == before.output
    assert re.search(rf"fakeshop\s+│ {original.id}\s+│ already scanned\s+│ skipped", after.output)
    assert len(model.calls) == calls


QUESTION_NOTE = "chat with auth of 20261125-114504-e864"


def refused_before_anything_runs(
    store: LocalRunStore, model: ScriptedChatModel, result: Result, runs: int
) -> None:
    assert result.exit_code == 1, result.output
    assert "chat with" in result.output
    assert len(store.list_runs()) == runs
    assert model.calls == []


def test_a_scan_label_that_looks_like_the_note_of_a_question_is_refused(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    result = runner.invoke(
        app,
        [
            "bench",
            "scan",
            "--label",
            QUESTION_NOTE,
            "--flow",
            str(flow),
            "--data-root",
            str(data_root),
        ],
        obj={"model_provider": provider_for(model)},
        env={"COLUMNS": "200"},
    )

    refused_before_anything_runs(store, model, result, 0)


def test_a_new_label_of_a_bench_rerun_that_looks_like_the_note_of_a_question_is_refused(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    arguments = ["--label", "base", "--flow", str(flow), "--data-root", str(data_root)]
    based = runner.invoke(
        app,
        ["bench", "scan", *arguments],
        obj={"model_provider": provider_for(model)},
    )
    assert based.exit_code == 0, based.output
    model.calls.clear()

    result = runner.invoke(
        app,
        ["bench", "rerun", *arguments, "--from", "report", "--as", QUESTION_NOTE],
        obj={"model_provider": provider_for(model)},
        env={"COLUMNS": "200"},
    )

    refused_before_anything_runs(store, model, result, 1)


def test_a_run_rerun_label_that_looks_like_the_note_of_a_question_is_refused(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    original = scanned(store, data_root, flow, model)
    model.calls.clear()

    result = runner.invoke(
        app,
        [
            *["run", "rerun", original.id, "--from", "report"],
            *["--flow", str(flow), "--label", QUESTION_NOTE],
        ],
        obj={"model_provider": provider_for(model)},
        env={"COLUMNS": "200"},
    )

    refused_before_anything_runs(store, model, result, 1)


def rerun_after(
    data_root: Path, flow: Path, model: ScriptedChatModel, asked: Run, *arguments: str
) -> Result:
    return runner.invoke(
        app,
        ["run", "rerun", asked.id, "--from", "report", "--flow", str(flow), *arguments],
        obj={"model_provider": provider_for(model)},
        env={"COLUMNS": "200"},
    )


def test_a_rerun_that_keeps_a_chatted_node_does_not_fill_the_quota_of_a_label(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    original = scanned(store, data_root, flow, model)
    default = model.respond
    model.respond = lambda messages: text("Because token_required guards it.")
    asked = ask(store, model, original)
    model.respond = default
    kept = rerun_after(data_root, flow, model, asked, "--label", "wanted")
    assert kept.exit_code == 0, kept.output
    [rerun] = [run for run in store.list_runs() if run.note == "wanted"]
    assert rerun.status is RunStatus.SUCCEEDED
    assert human_nodes(store, rerun.id) == ["auth"]

    result = runner.invoke(
        app,
        [
            *["bench", "scan", "--set", "dev", "--label", "wanted", "--runs", "1"],
            *["--flow", str(flow), "--data-root", str(data_root)],
        ],
        obj={"model_provider": provider_for(model)},
        env={"COLUMNS": "200"},
    )

    assert result.exit_code == 0, result.output
    assert re.search(r"fakeshop\s+│ \S+\s+│ started\s+│ succeeded", result.output)
    runs = [run for run in store.list_runs() if run.note == "wanted"]
    assert [human_nodes(store, run.id) for run in runs] == [["auth"], []]


def test_a_rerun_that_keeps_a_chatted_node_is_not_the_run_of_another_flow_version(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    original = scanned(store, data_root, flow, model)
    default = model.respond
    model.respond = lambda messages: text("Because token_required guards it.")
    asked = ask(store, model, original)
    model.respond = default
    (flow.parent / "prompts" / "report.md").write_text("REPORT2", encoding="utf-8")
    kept = rerun_after(data_root, flow, model, asked)
    assert kept.exit_code == 0, kept.output

    result = scan(data_root, flow, model)

    assert result.exit_code == 0, result.output
    assert re.search(
        rf"fakeshop\s+│ {original.id}\s+│ only runs of another flow version\s+│ skipped",
        result.output,
    )
