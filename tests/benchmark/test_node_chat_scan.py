import re
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from benchmarks.scoring.answers import Case
from benchmarks.scoring.runs import latest_scorable_run
from fakes import ScriptedChatModel, provider_for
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
    found, _ = latest_scorable_run(store, fakeshop)
    assert found is not None
    assert found.run.id == original.id
