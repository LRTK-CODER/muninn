import json
from dataclasses import replace

import pytest
from test_engine import Env as EngineEnv
from test_engine import env as engine_env
from test_running_audit_nodes import Env as AuditEnv
from test_running_audit_nodes import env as audit_env

from demo import SCHEMAS
from fakes import FakeProvider, provider_for
from muninn.core.errors import ModelUnavailableError
from muninn.core.flow import AuditNode, Flow, ModelSpec, load_flow
from muninn.core.models import RunStatus
from muninn.flow.ports import ChatModel

__all__ = ["audit_env", "engine_env"]


class Recording:
    """A provider that notes each spec it is asked for, then answers like the scripted one."""

    def __init__(self, inner: FakeProvider) -> None:
        self.inner = inner
        self.asked: list[ModelSpec] = []

    def chat_model(self, spec: ModelSpec) -> ChatModel:
        self.asked.append(spec)
        return self.inner.chat_model(spec)

    def seen(self) -> list[tuple[str, str | None]]:
        return [(str(spec), spec.effort) for spec in self.asked]


def with_efforts(flow: Flow, efforts: dict[int, str]) -> Flow:
    raw = json.loads(flow.model_dump_json())
    for position, effort in efforts.items():
        raw["nodes"][position]["effort"] = effort
    return Flow.model_validate(raw)


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh"])
def test_an_audit_node_asks_for_its_main_model_with_its_effort(
    audit_env: AuditEnv, effort: str
) -> None:
    provider = Recording(provider_for(audit_env.model))

    audit_env.engine(provider=provider).start(
        audit_env.project, with_efforts(audit_env.flow(), {0: effort})
    )

    assert provider.seen()[0] == ("codex:scripted", effort)


def test_the_sub_agents_of_an_audit_node_ask_for_their_model_with_the_effort_of_the_node(
    audit_env: AuditEnv,
) -> None:
    provider = Recording(provider_for(audit_env.model))
    flow = with_efforts(audit_env.flow(subagent_model="codex:scripted-sub"), {0: "high"})

    audit_env.engine(provider=provider).start(audit_env.project, flow)

    assert provider.seen() == [("codex:scripted", "high"), ("codex:scripted-sub", "high")]


def test_the_sub_agents_that_share_the_main_model_ask_with_the_same_effort(
    audit_env: AuditEnv,
) -> None:
    provider = Recording(provider_for(audit_env.model))

    audit_env.engine(provider=provider).start(
        audit_env.project, with_efforts(audit_env.flow(), {0: "xhigh"})
    )

    assert provider.seen() == [("codex:scripted", "xhigh"), ("codex:scripted", "xhigh")]


def test_an_audit_node_without_effort_asks_with_no_effort(audit_env: AuditEnv) -> None:
    provider = Recording(provider_for(audit_env.model))

    audit_env.engine(provider=provider).start(
        audit_env.project, audit_env.flow(subagent_model="codex:scripted-sub")
    )

    assert provider.seen() == [("codex:scripted", None), ("codex:scripted-sub", None)]


def test_each_agent_node_asks_with_its_own_effort(engine_env: EngineEnv) -> None:
    flow = with_efforts(load_flow(engine_env.flow_path, SCHEMAS), {0: "high", 2: "low"})
    provider = Recording(engine_env.engine.provider)  # type: ignore[arg-type]

    run = replace(engine_env.engine, provider=provider).start(engine_env.project, flow)

    assert run.status is RunStatus.SUCCEEDED
    assert [effort for _, effort in provider.seen()] == ["high", None, "low"]


def test_a_node_with_an_effort_on_a_model_the_provider_cannot_serve_still_fails_before_any_call(
    audit_env: AuditEnv,
) -> None:
    provider = Recording(FakeProvider(None, unavailable="no model"))

    with pytest.raises(ModelUnavailableError):
        audit_env.engine(provider=provider).start(
            audit_env.project, with_efforts(audit_env.flow(), {0: "high"})
        )

    assert provider.seen() == [("codex:scripted", "high")]


def test_only_the_node_effort_counts_when_its_model_spec_carries_one(audit_env: AuditEnv) -> None:
    provider = Recording(provider_for(audit_env.model))
    flow = audit_env.flow(subagent_model="codex:scripted-sub")
    [node] = flow.nodes
    assert isinstance(node, AuditNode)
    carried = node.model_copy(
        update={
            "model": node.model.model_copy(update={"effort": "high"}),
            "subagent_model": ModelSpec(provider="codex", name="scripted-sub", effort="high"),
        }
    )

    audit_env.engine(provider=provider).start(
        audit_env.project, flow.model_copy(update={"nodes": [carried]})
    )

    assert provider.seen() == [("codex:scripted", None), ("codex:scripted-sub", None)]
