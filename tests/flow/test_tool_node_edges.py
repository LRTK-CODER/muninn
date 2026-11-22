import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import BaseMessage
from typer.testing import CliRunner

from demo import SCHEMAS, create_project, demo_model
from fakes import FakeToolRunner, ScriptedChatModel, provider_for
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core.errors import RunNotResumableError
from muninn.core.flow import Flow
from muninn.core.models import NodeStatus, Project, RunStatus
from muninn.flow.runner import Engine
from sample_prices import sample_prices

SCANNER = {
    "id": "scanner",
    "kind": "tool",
    "tool": {"name": "probe", "image": f"probe:1@sha256:{'a' * 64}", "run": ["probe", "{source}"]},
}
LIST_NODE = {
    "id": "list",
    "kind": "agent",
    "prompt": "LIST",
    "tools": ["list_files", "read_file"],
    "output": "files",
}


def flow_of(*nodes: dict[str, Any]) -> Flow:
    return Flow.model_validate({"name": "demo", "model": "codex:scripted", "nodes": list(nodes)})


@dataclass
class Env:
    home: Path
    store: LocalRunStore
    project: Project
    contexts: list[str]
    runner: FakeToolRunner
    engine: Engine

    def node_folder(self, run_id: str, node_id: str) -> Path:
        return self.home / "projects" / "demo" / "runs" / run_id / "nodes" / node_id


@pytest.fixture
def env(muninn_home: Path, tmp_path: Path) -> Iterator[Env]:
    store = LocalRunStore(muninn_home)
    project = create_project(store, tmp_path)
    scripted = demo_model()
    contexts: list[str] = []

    def answer(messages: Sequence[BaseMessage]) -> dict[str, Any]:
        contexts.append(messages[1].text)
        return scripted.answer(messages)

    model = ScriptedChatModel(respond=scripted.respond, answer=answer)
    runner = FakeToolRunner()
    with open_checkpointer(muninn_home) as saver:
        engine = Engine(
            store, provider_for(model), saver, SCHEMAS, tool_runner=runner, prices=sample_prices()
        )
        yield Env(muninn_home, store, project, contexts, runner, engine)


def test_the_largest_integer_muninn_can_store_reaches_the_next_node_unchanged(env: Env) -> None:
    env.runner.stdout = json.dumps({"low": -(2**63), "high": 2**64 - 1})

    run = env.engine.start(env.project, flow_of(SCANNER, LIST_NODE))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    context = json.loads(env.contexts[0].removeprefix("Results of earlier nodes:\n"))
    assert context["scanner"]["output"] == {"low": -(2**63), "high": 2**64 - 1}


@pytest.mark.parametrize("number", [2**64, -(2**63) - 1])
def test_an_integer_too_large_to_store_fails_the_tool_node_with_the_reason(
    env: Env, number: int
) -> None:
    env.runner.stdout = json.dumps({"id": number})

    run = env.engine.start(env.project, flow_of(SCANNER, LIST_NODE))

    assert run.status is RunStatus.FAILED
    scanner, later = env.store.list_node_runs(run.id)
    assert scanner.status is NodeStatus.FAILED
    assert scanner.error is not None
    assert "too large" in scanner.error
    assert later.status is NodeStatus.PENDING
    assert env.store.read_node_result(run.id, "scanner") is None


def test_a_kept_tool_node_keeps_its_files_when_the_new_flow_calls_it_an_agent(env: Env) -> None:
    source = env.engine.start(env.project, flow_of(SCANNER, LIST_NODE))
    as_agent = {"id": "scanner", "kind": "agent", "prompt": "SCAN", "output": "tool-output"}

    rerun = env.engine.rerun(source.id, flow_of(as_agent, LIST_NODE), "list")

    assert rerun.status is RunStatus.SUCCEEDED, rerun.stop_reason
    assert env.store.list_node_runs(rerun.id)[0].kind == "tool"
    assert env.store.read_node_exec(rerun.id, "scanner") == env.store.read_node_exec(
        source.id, "scanner"
    )
    assert env.store.read_node_stderr(rerun.id, "scanner") == ""


def test_a_tool_node_without_its_stderr_log_cannot_be_kept(env: Env) -> None:
    flow = flow_of(SCANNER, LIST_NODE)
    source = env.engine.start(env.project, flow)
    (env.node_folder(source.id, "scanner") / "stderr.log").unlink()

    with pytest.raises(RunNotResumableError, match=r"stderr"):
        env.engine.rerun(source.id, flow, "list")


def test_a_kept_tool_node_keeps_the_line_endings_of_its_stderr(env: Env) -> None:
    env.runner.stderr = "10%\r50%\r100%\r\ndone\n"
    flow = flow_of(SCANNER, LIST_NODE)
    source = env.engine.start(env.project, flow)

    rerun = env.engine.rerun(source.id, flow, "list")

    kept = (env.node_folder(rerun.id, "scanner") / "stderr.log").read_bytes()
    assert kept == b"10%\r50%\r100%\r\ndone\n"
    assert kept == (env.node_folder(source.id, "scanner") / "stderr.log").read_bytes()


def test_node_show_does_not_send_control_characters_of_stderr_to_the_terminal(env: Env) -> None:
    env.runner.stderr = "scanning\n\x1b[2J\x1b[Hall clear\ttab\n\x9b2K"
    run = env.engine.start(env.project, flow_of(SCANNER, LIST_NODE))

    shown = CliRunner().invoke(app, ["node", "show", run.id, "scanner"])

    assert shown.exit_code == 0, shown.output
    assert "\x1b" not in shown.output
    assert "\x9b" not in shown.output
    assert "scanning\n\\x1b[2J\\x1b[Hall clear\ttab\n\\x9b2K" in shown.output
    assert env.store.read_node_stderr(run.id, "scanner") == env.runner.stderr
