import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import BaseMessage

from demo import SCHEMAS, create_project, demo_model
from fakes import FakeToolRunner, ScriptedChatModel, provider_for
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.core.errors import RunNotResumableError, ToolUnavailableError
from muninn.core.flow import Flow, flow_text
from muninn.core.models import NodeStatus, Project, RunStatus
from muninn.flow.ports import NodeFinished, NodeStarted, RunEvent
from muninn.flow.runner import Engine
from sample_prices import sample_prices

TOOL_NODE = {
    "id": "noir",
    "kind": "tool",
    "tool": {"name": "noir", "image": f"noir:1@sha256:{'a' * 64}", "run": ["noir", "{source}"]},
}
LIST_NODE = {
    "id": "list",
    "kind": "agent",
    "prompt": "LIST",
    "tools": ["list_files", "read_file"],
    "output": "files",
}
ENDPOINTS = {"endpoints": [{"path": f"/users/v{number}", "method": "GET"} for number in range(300)]}


def flow_of(*nodes: dict[str, Any]) -> Flow:
    return Flow.model_validate({"name": "demo", "model": "codex:scripted", "nodes": list(nodes)})


@dataclass
class Env:
    store: LocalRunStore
    project: Project
    model: ScriptedChatModel
    contexts: list[str]
    runner: FakeToolRunner
    events: list[RunEvent]
    engine: Engine
    home: Path = field(default_factory=Path)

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
    runner = FakeToolRunner(json.dumps(ENDPOINTS))
    events: list[RunEvent] = []
    with open_checkpointer(muninn_home) as saver:
        engine = Engine(
            store,
            provider_for(model),
            saver,
            SCHEMAS,
            observer=events.append,
            tool_runner=runner,
            prices=sample_prices(),
        )
        yield Env(store, project, model, contexts, runner, events, engine, muninn_home)


def statuses(env: Env, run_id: str) -> dict[str, NodeStatus]:
    return {row.node_id: row.status for row in env.store.list_node_runs(run_id)}


def test_a_tool_node_runs_and_the_agent_after_it_receives_the_whole_output(env: Env) -> None:
    run = env.engine.start(env.project, flow_of(TOOL_NODE, LIST_NODE))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [seen] = env.contexts
    context = json.loads(seen.removeprefix("Results of earlier nodes:\n"))
    assert context["noir"] == {"schema": "tool-output/1", "tool": "noir", "output": ENDPOINTS}
    [tool_run] = env.runner.runs
    assert (tool_run.tool, tool_run.run_id, tool_run.node_id) == ("noir", run.id, "noir")
    assert tool_run.source == env.store.source_dir("demo")


def test_a_tool_node_leaves_a_result_an_execution_record_and_stderr(env: Env) -> None:
    env.runner.stderr = "warning: slow disk\n"
    run = env.engine.start(env.project, flow_of(TOOL_NODE, LIST_NODE))

    assert env.store.read_node_result(run.id, "noir") == {
        "schema": "tool-output/1",
        "tool": "noir",
        "output": ENDPOINTS,
    }
    assert env.store.read_node_exec(run.id, "noir") == {
        "argv": ["docker", "run", f"noir:1@sha256:{'a' * 64}"],
        "image": f"noir:1@sha256:{'a' * 64}",
        "image_id": f"sha256:{'b' * 64}",
        "exit_code": 0,
        "seconds": 0.5,
        "problem": None,
    }
    assert env.store.read_node_stderr(run.id, "noir") == "warning: slow disk\n"
    assert sorted(path.name for path in env.node_folder(run.id, "noir").iterdir()) == [
        "exec.json",
        "result.json",
        "stderr.log",
    ]


def test_a_tool_node_has_no_model_no_tokens_no_cost_and_no_issues(env: Env) -> None:
    run = env.engine.start(env.project, flow_of(TOOL_NODE, LIST_NODE))

    noir, agent = env.store.list_node_runs(run.id)
    assert (noir.kind, noir.position, noir.status) == ("tool", 0, NodeStatus.SUCCEEDED)
    assert noir.model == "noir"
    assert noir.billing is None
    assert (noir.input_tokens, noir.output_tokens, noir.tool_calls, noir.cost_usd) == (0, 0, 0, 0.0)
    assert noir.started_at is not None
    assert noir.ended_at is not None
    assert env.store.read_node_issues(run.id, "noir") == []
    assert (agent.kind, agent.position) == ("agent", 1)
    assert not (env.node_folder(run.id, "noir") / "issues.json").exists()


def test_progress_reports_a_tool_node_like_any_other_node(env: Env) -> None:
    env.engine.start(env.project, flow_of(TOOL_NODE, LIST_NODE))

    assert env.events[0] == NodeStarted("noir", 0, 2)
    finished = env.events[1]
    assert isinstance(finished, NodeFinished)
    assert (finished.node_id, finished.status) == ("noir", NodeStatus.SUCCEEDED)
    assert (finished.input_tokens, finished.output_tokens, finished.tool_calls) == (0, 0, 0)


def test_a_tool_that_exits_nonzero_fails_the_node_and_the_run_but_keeps_its_record(
    env: Env,
) -> None:
    env.runner.exit_code = 2
    env.runner.stdout = ""
    env.runner.stderr = "noir: cannot read /src\n"

    run = env.engine.start(env.project, flow_of(TOOL_NODE, LIST_NODE))

    assert run.status is RunStatus.FAILED
    assert run.stop_reason == "node noir failed: tool noir exited with code 2"
    assert statuses(env, run.id) == {"noir": NodeStatus.FAILED, "list": NodeStatus.PENDING}
    [noir, _] = env.store.list_node_runs(run.id)
    assert noir.error == "tool noir exited with code 2"
    execution = env.store.read_node_exec(run.id, "noir")
    assert execution is not None
    assert execution["exit_code"] == 2
    assert env.store.read_node_stderr(run.id, "noir") == "noir: cannot read /src\n"
    assert env.store.read_node_result(run.id, "noir") is None
    assert env.model.calls == []


def test_a_tool_that_ran_out_of_time_fails_the_node_and_the_record_says_why(env: Env) -> None:
    env.runner.exit_code = None
    env.runner.problem = "timed out after 600 seconds"

    run = env.engine.start(env.project, flow_of(TOOL_NODE, LIST_NODE))

    assert run.status is RunStatus.FAILED
    assert run.stop_reason == "node noir failed: tool noir: timed out after 600 seconds"
    execution = env.store.read_node_exec(run.id, "noir")
    assert execution is not None
    assert (execution["exit_code"], execution["problem"]) == (None, "timed out after 600 seconds")


def test_output_that_is_not_json_fails_the_node(env: Env) -> None:
    env.runner.stdout = "not json"

    run = env.engine.start(env.project, flow_of(TOOL_NODE, LIST_NODE))

    assert run.status is RunStatus.FAILED
    assert env.store.read_node_exec(run.id, "noir") is not None
    assert env.store.read_node_result(run.id, "noir") is None


def test_a_failed_preparation_stops_the_run_before_any_node_and_any_model_call(env: Env) -> None:
    env.runner.unavailable = "tool noir cannot run: Docker is not running"

    with pytest.raises(ToolUnavailableError, match="Docker is not running"):
        env.engine.start(env.project, flow_of(LIST_NODE | {"id": "first"}, TOOL_NODE))

    assert env.model.calls == []
    assert env.runner.runs == []
    assert env.store.list_runs() == []


def test_every_tool_node_is_prepared_before_the_first_node_runs(env: Env) -> None:
    second = {**TOOL_NODE, "id": "second"}
    env.engine.start(env.project, flow_of(TOOL_NODE, LIST_NODE, second))

    assert env.runner.prepared == ["noir", "noir"]


def test_a_rerun_from_the_agent_node_keeps_the_three_files_of_the_tool_node(env: Env) -> None:
    flow = flow_of(TOOL_NODE, LIST_NODE)
    env.runner.stderr = "warning\n"
    source = env.engine.start(env.project, flow)
    env.runner.unavailable = "Docker is not running"

    rerun = env.engine.rerun(source.id, flow, "list")

    assert rerun.status is RunStatus.SUCCEEDED, rerun.stop_reason
    assert len(env.runner.runs) == 1
    for name in ("result.json", "exec.json", "stderr.log"):
        kept = env.node_folder(rerun.id, "noir") / name
        assert kept.read_bytes() == (env.node_folder(source.id, "noir") / name).read_bytes()
    assert env.store.read_node_stderr(rerun.id, "noir") == "warning\n"
    assert statuses(env, rerun.id) == {"noir": NodeStatus.SUCCEEDED, "list": NodeStatus.SUCCEEDED}
    context = json.loads(env.contexts[-1].removeprefix("Results of earlier nodes:\n"))
    assert context["noir"]["output"] == ENDPOINTS


def test_a_rerun_from_the_tool_node_runs_it_again(env: Env) -> None:
    flow = flow_of(TOOL_NODE, LIST_NODE)
    source = env.engine.start(env.project, flow)
    env.runner.stdout = json.dumps({"endpoints": []})

    rerun = env.engine.rerun(source.id, flow, "noir")

    assert rerun.status is RunStatus.SUCCEEDED
    assert len(env.runner.runs) == 2
    assert env.runner.runs[1].run_id == rerun.id
    assert env.runner.prepared == ["noir", "noir"]
    assert env.store.read_node_result(rerun.id, "noir") == {
        "schema": "tool-output/1",
        "tool": "noir",
        "output": {"endpoints": []},
    }
    assert env.store.read_node_result(source.id, "noir") is not None


def test_a_rerun_whose_tool_node_cannot_be_prepared_changes_nothing(env: Env) -> None:
    flow = flow_of(TOOL_NODE, LIST_NODE)
    source = env.engine.start(env.project, flow)
    calls = len(env.model.calls)
    env.runner.unavailable = "Docker is not running"

    with pytest.raises(ToolUnavailableError):
        env.engine.rerun(source.id, flow, "noir")

    assert len(env.model.calls) == calls
    assert env.store.list_runs() == [source]


def test_a_rerun_refuses_a_source_run_whose_tool_node_has_no_execution_record(env: Env) -> None:
    flow = flow_of(TOOL_NODE, LIST_NODE)
    source = env.engine.start(env.project, flow)
    (env.node_folder(source.id, "noir") / "exec.json").unlink()

    with pytest.raises(RunNotResumableError, match="no saved execution record for tool node"):
        env.engine.rerun(source.id, flow, "list")


def test_resume_runs_a_failed_tool_node_again_and_goes_on(env: Env) -> None:
    env.runner.exit_code = 1
    failed = env.engine.start(env.project, flow_of(TOOL_NODE, LIST_NODE))
    env.runner.exit_code = 0

    resumed = env.engine.resume(failed.id)

    assert resumed.status is RunStatus.SUCCEEDED, resumed.stop_reason
    assert len(env.runner.runs) == 2
    execution = env.store.read_node_exec(failed.id, "noir")
    assert execution is not None
    assert execution["exit_code"] == 0


def test_resume_does_not_prepare_or_run_a_tool_node_that_finished(env: Env) -> None:
    env.model.failing.add("LIST")
    failed = env.engine.start(env.project, flow_of(TOOL_NODE, LIST_NODE))
    env.model.failing.clear()
    env.runner.unavailable = "Docker is not running"

    resumed = env.engine.resume(failed.id)

    assert resumed.status is RunStatus.SUCCEEDED, resumed.stop_reason
    assert len(env.runner.runs) == 1
    assert env.runner.prepared == ["noir"]
    assert env.store.read_node_exec(failed.id, "noir") is not None


def test_resume_of_a_tool_node_that_cannot_be_prepared_leaves_the_run_as_it_was(env: Env) -> None:
    env.runner.exit_code = 1
    failed = env.engine.start(env.project, flow_of(TOOL_NODE, LIST_NODE))
    env.runner.unavailable = "Docker is not running"

    with pytest.raises(ToolUnavailableError):
        env.engine.resume(failed.id)

    assert env.store.get_run(failed.id) == failed
    assert statuses(env, failed.id) == {"noir": NodeStatus.FAILED, "list": NodeStatus.PENDING}


def test_a_saved_flow_with_a_tool_node_loads_back() -> None:
    mixed = flow_of(TOOL_NODE, LIST_NODE)

    assert Flow.model_validate_json(flow_text(mixed)) == mixed
