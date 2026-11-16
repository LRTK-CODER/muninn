from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import ScriptedChatModel, provider_for, tool_call
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.core.flow import load_flow
from muninn.core.models import Project, RunStatus
from muninn.flow.agent import FINAL_INSTRUCTION, SUBMIT_TOOL
from muninn.flow.ports import StructuredOutput
from muninn.flow.runner import Engine
from sample_prices import sample_prices

LINE = {"file": "api_views/users.py", "line": 1}


def endpoint_auth(evidence: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "endpoints": [
            {
                "method": "GET",
                "path": "/users/v1",
                "access": "authenticated",
                "reason": "token_required guards the route",
                "found_by": "agent",
                "evidence": evidence or [LINE],
            }
        ]
    }


@dataclass
class Env:
    store: LocalRunStore
    model: ScriptedChatModel
    engine: Engine
    project: Project
    flow_path: Path


@pytest.fixture(params=list(StructuredOutput))
def env(request: pytest.FixtureRequest, muninn_home: Path, tmp_path: Path) -> Iterator[Env]:
    store = LocalRunStore(muninn_home)
    model = demo_model()
    model.structured_output = request.param
    with open_checkpointer(muninn_home) as saver:
        yield Env(
            store=store,
            model=model,
            engine=Engine(store, provider_for(model), saver, SCHEMAS, prices=sample_prices()),
            project=create_project(store, tmp_path),
            flow_path=write_flow(tmp_path / "flow"),
        )


def submit_when_done(env: Env, auth: Sequence[AIMessage] = ()) -> None:
    """Make every node call submit_result where it would have written its closing prose.

    The replies in `auth` replace that call for the first AUTH turns after the tool call.
    """
    model = env.model
    prose = model.respond
    queued = list(auth)

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        reply = prose(messages)
        if reply.tool_calls:
            return reply
        if messages[0].text == "AUTH" and queued:
            return queued.pop(0)
        return tool_call(SUBMIT_TOOL, model.answer(messages), "s1")

    model.respond = respond


def finish(env: Env) -> str:
    run = env.engine.start(env.project, load_flow(env.flow_path, SCHEMAS))
    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    return run.id


def auth_roles(env: Env, run_id: str) -> list[str]:
    return [m["role"] for m in env.store.read_messages(run_id, "auth")]


def test_a_node_that_submits_ends_without_a_second_structured_call(env: Env) -> None:
    submit_when_done(env)

    run_id = finish(env)

    assert env.model.structured_calls == []
    assert env.model.bound == [["list_files", "read_file"], ["grep"], []]
    messages = env.store.read_messages(run_id, "auth")
    assert [m["role"] for m in messages] == [
        "system",
        "muninn",
        "muninn",
        "assistant",
        "tool",
        "assistant",
    ]
    assert all(FINAL_INSTRUCTION not in m["content"] for m in messages)
    [call] = messages[-1]["tool_calls"]
    assert call["name"] == SUBMIT_TOOL
    assert call["args"]["endpoints"][0]["path"] == "/users/v1"
    saved = env.store.read_node_result(run_id, "auth")
    assert saved is not None
    assert saved["endpoints"] == call["args"]["endpoints"]
    assert env.store.read_node_issues(run_id, "auth") == []


def test_the_submit_call_is_not_counted_as_a_tool_call_and_its_tokens_are_counted(
    env: Env,
) -> None:
    submit_when_done(env)

    run_id = finish(env)

    nodes = {n.node_id: n for n in env.store.list_node_runs(run_id)}
    assert (nodes["list"].input_tokens, nodes["list"].output_tokens, nodes["list"].tool_calls) == (
        300,
        30,
        2,
    )
    assert (nodes["auth"].input_tokens, nodes["auth"].output_tokens, nodes["auth"].tool_calls) == (
        200,
        20,
        1,
    )
    assert (
        nodes["report"].input_tokens,
        nodes["report"].output_tokens,
        nodes["report"].tool_calls,
    ) == (100, 10, 0)


def test_a_node_that_ends_with_prose_still_gets_the_structured_answer(env: Env) -> None:
    run_id = finish(env)

    assert env.model.structured_calls == ["LIST", "AUTH", "REPORT"]
    messages = env.store.read_messages(run_id, "auth")
    assert messages[-2]["content"] == FINAL_INSTRUCTION
    assert env.store.read_node_result(run_id, "auth") is not None


def test_an_invalid_submit_goes_back_as_the_result_of_the_call_and_the_fix_is_kept(
    env: Env,
) -> None:
    submit_when_done(env, [tool_call(SUBMIT_TOOL, {"unexpected": True}, "bad")])

    run_id = finish(env)

    assert env.model.structured_calls == ["AUTH"]
    messages = env.store.read_messages(run_id, "auth")
    assert [m["role"] for m in messages[-3:]] == ["assistant", "muninn", "assistant"]
    feedback = next(m for m in messages if m.get("tool_call_id") == "bad")
    assert feedback["role"] == "muninn"
    assert "does not match endpoint-auth/1" in feedback["content"]
    assert env.store.read_node_result(run_id, "auth") is not None


def test_a_submit_that_fails_a_check_goes_back_for_review(env: Env) -> None:
    past_the_end = endpoint_auth([LINE, {"file": "api_views/users.py", "line": 90}])
    submit_when_done(env, [tool_call(SUBMIT_TOOL, past_the_end, "late")])

    run_id = finish(env)

    assert env.model.structured_calls == ["AUTH"]
    feedback = next(
        m for m in env.store.read_messages(run_id, "auth") if m.get("tool_call_id") == "late"
    )
    assert "endpoints[0].evidence[1]: line 90 is past the end" in feedback["content"]
    saved = env.store.read_node_result(run_id, "auth")
    assert saved is not None
    assert len(saved["endpoints"][0]["evidence"]) == 1
    assert env.store.read_node_issues(run_id, "auth") == []


def test_a_submit_with_unreadable_arguments_goes_back_for_review(env: Env) -> None:
    broken = AIMessage(
        content="",
        invalid_tool_calls=[
            {
                "type": "invalid_tool_call",
                "id": "cut",
                "name": SUBMIT_TOOL,
                "args": "{",
                "error": "cut off",
            }
        ],
    )
    submit_when_done(env, [broken])

    run_id = finish(env)

    assert env.model.structured_calls == ["AUTH"]
    feedback = next(
        m for m in env.store.read_messages(run_id, "auth") if m.get("tool_call_id") == "cut"
    )
    assert "cut off" in feedback["content"]


def test_a_submit_next_to_other_tool_calls_is_refused_and_the_tools_still_run(env: Env) -> None:
    both = AIMessage(
        content="",
        tool_calls=[
            {"id": "g", "name": "grep", "args": {"pattern": "def"}},
            {"id": "s", "name": SUBMIT_TOOL, "args": endpoint_auth()},
        ],
        usage_metadata={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
    )
    submit_when_done(env, [both])

    run_id = finish(env)

    messages = env.store.read_messages(run_id, "auth")
    answered = {m["tool_call_id"]: m for m in messages if "tool_call_id" in m}
    assert answered["g"]["role"] == "tool"
    assert answered["s"]["role"] == "muninn"
    assert "alone" in answered["s"]["content"]
    assert env.model.structured_calls == []
    [auth] = [n for n in env.store.list_node_runs(run_id) if n.node_id == "auth"]
    assert auth.tool_calls == 2


def test_feedback_for_a_submit_is_a_tool_message(env: Env) -> None:
    submit_when_done(env, [tool_call(SUBMIT_TOOL, {"unexpected": True}, "bad")])
    seen: list[list[BaseMessage]] = []
    structured = env.model.answer

    def answer(messages: Sequence[BaseMessage]) -> dict[str, Any]:
        if messages[0].text == "AUTH":
            seen.append(list(messages))
        return structured(messages)

    env.model.answer = answer

    finish(env)

    [round_two] = seen
    assert isinstance(round_two[-1], ToolMessage)
    assert round_two[-1].tool_call_id == "bad"
