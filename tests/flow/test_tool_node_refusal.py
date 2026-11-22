from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import ScriptedChatModel, provider_for
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.core.errors import FlowLoadError
from muninn.core.flow import Flow, flow_text, load_flow
from muninn.core.models import Project
from muninn.flow.runner import Engine
from sample_prices import sample_prices

TOOL_NODE = {
    "id": "noir",
    "kind": "tool",
    "tool": {"name": "noir", "image": f"noir:1@sha256:{'a' * 64}", "run": ["noir", "{source}"]},
}


@dataclass
class Env:
    store: LocalRunStore
    project: Project
    engine: Engine
    model: ScriptedChatModel
    flow: Flow


@pytest.fixture
def env(muninn_home: Path, tmp_path: Path) -> Iterator[Env]:
    store = LocalRunStore(muninn_home)
    project = create_project(store, tmp_path)
    model = demo_model()
    flow = load_flow(write_flow(tmp_path / "flow"), SCHEMAS)
    with open_checkpointer(muninn_home) as saver:
        engine = Engine(store, provider_for(model), saver, SCHEMAS, prices=sample_prices())
        yield Env(store, project, engine, model, flow)


def with_tool_node(flow: Flow) -> Flow:
    nodes = [TOOL_NODE, *(node.model_dump() for node in flow.nodes)]
    return Flow.model_validate({**flow.model_dump(), "nodes": nodes})


def test_starting_a_flow_with_a_tool_node_fails_before_any_node_runs(env: Env) -> None:
    with pytest.raises(FlowLoadError, match="node noir: this version of muninn cannot run tool"):
        env.engine.start(env.project, with_tool_node(env.flow))

    assert env.model.calls == []
    assert env.store.list_runs() == []


def test_rerunning_with_a_flow_that_holds_a_tool_node_fails_before_any_node_runs(env: Env) -> None:
    source = env.engine.start(env.project, env.flow)
    calls = len(env.model.calls)

    with pytest.raises(FlowLoadError, match="cannot run tool nodes"):
        env.engine.rerun(source.id, with_tool_node(env.flow), "list")

    assert len(env.model.calls) == calls
    assert env.store.list_runs() == [source]


def test_a_saved_flow_with_a_tool_node_loads_back(env: Env) -> None:
    mixed = with_tool_node(env.flow)

    assert Flow.model_validate_json(flow_text(mixed)) == mixed
