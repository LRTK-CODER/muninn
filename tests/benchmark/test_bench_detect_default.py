from collections.abc import Sequence
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage
from typer.testing import CliRunner, Result

from auth_model import node_by_prompt
from fakes import ScriptedChatModel, provider_for, text
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core.flow import BUNDLED_FLOWS
from muninn.core.models import RunStatus

runner = CliRunner()

SCAN = BUNDLED_FLOWS / "scan" / "flow.yaml"
EMPTY: dict[str, dict[str, Any]] = {
    "endpoints": {"endpoints": []},
    "auth": {"endpoints": []},
    "vulnerabilities": {"findings": []},
    "report": {"text": "Nothing was found."},
}


def detect_model() -> ScriptedChatModel:
    nodes = node_by_prompt(SCAN)

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        return text("Nothing to report.")

    def answer(messages: Sequence[BaseMessage]) -> dict[str, Any]:
        return EMPTY[nodes[messages[0].text]]

    return ScriptedChatModel(respond=respond, answer=answer)


def bench(model: ScriptedChatModel, command: str, data_root: Path, *arguments: str) -> Result:
    return runner.invoke(
        app,
        ["bench", command, *arguments, "--data-root", str(data_root)],
        obj={"model_provider": provider_for(model)},
        env={"COLUMNS": "200"},
    )


def test_a_scan_without_a_flow_runs_the_detect_flow(
    store: LocalRunStore, data_root: Path, fetches: list[str]
) -> None:
    result = bench(detect_model(), "scan", data_root)

    assert result.exit_code == 0, result.output
    [run] = store.list_runs("fakeshop")
    assert (run.flow_name, run.status) == ("detect", RunStatus.SUCCEEDED)
    assert [node.node_id for node in store.list_node_runs(run.id)] == [
        "endpoints",
        "auth",
        "vulnerabilities",
    ]


def test_a_rerun_without_a_flow_reruns_with_the_detect_flow(
    store: LocalRunStore, data_root: Path, fetches: list[str]
) -> None:
    model = detect_model()
    bench(model, "scan", data_root, "--label", "base")

    result = bench(
        model, "rerun", data_root, "--label", "base", "--from", "vulnerabilities", "--as", "new"
    )

    assert result.exit_code == 0, result.output
    [new] = [run for run in store.list_runs("fakeshop") if run.note == "new"]
    assert (new.flow_name, new.status) == ("detect", RunStatus.SUCCEEDED)
    assert len(store.list_node_runs(new.id)) == 3


def test_a_rerun_without_a_flow_reruns_a_set_that_the_scan_flow_made(
    store: LocalRunStore, data_root: Path, fetches: list[str]
) -> None:
    model = detect_model()
    bench(model, "scan", data_root, "--label", "base", "--flow", "scan")

    result = bench(
        model, "rerun", data_root, "--label", "base", "--from", "vulnerabilities", "--as", "new"
    )

    assert result.exit_code == 0, result.output
    [base] = [run for run in store.list_runs("fakeshop") if run.note == "base"]
    [new] = [run for run in store.list_runs("fakeshop") if run.note == "new"]
    assert len(store.list_node_runs(base.id)) == 4
    assert (new.flow_name, new.status) == ("detect", RunStatus.SUCCEEDED)
    assert len(store.list_node_runs(new.id)) == 3
