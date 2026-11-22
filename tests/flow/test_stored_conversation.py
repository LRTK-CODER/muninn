import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import ScriptedChatModel, provider_for
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.core.flow import load_flow
from muninn.core.models import JsonObject, Project, RunStatus
from muninn.flow.ports import StructuredOutput
from muninn.flow.runner import Engine
from muninn.flow.stored_conversation import (
    UnknownRoleError,
    rebuild_conversation,
    saved_result_notice,
)
from sample_prices import sample_prices

AUTH_TOOLS = ["grep"]


@dataclass
class Env:
    store: LocalRunStore
    project: Project
    model: ScriptedChatModel
    engine: Engine
    flow_path: Path


@pytest.fixture(params=list(StructuredOutput))
def env(request: pytest.FixtureRequest, muninn_home: Path, tmp_path: Path) -> Iterator[Env]:
    store = LocalRunStore(muninn_home)
    model = demo_model()
    model.structured_output = request.param
    with open_checkpointer(muninn_home) as saver:
        yield Env(
            store=store,
            project=create_project(store, tmp_path),
            model=model,
            engine=Engine(store, provider_for(model), saver, SCHEMAS, prices=sample_prices()),
            flow_path=write_flow(tmp_path / "flow"),
        )


def endpoint_auth(lines_past_the_end: int) -> dict[str, Any]:
    evidence = [{"file": "api_views/users.py", "line": 1}] + [
        {"file": "api_views/users.py", "line": 90 + n} for n in range(lines_past_the_end)
    ]
    return {
        "endpoints": [
            {
                "method": "GET",
                "path": "/users/v1",
                "access": "authenticated",
                "reason": "token_required guards the route",
                "found_by": "agent",
                "evidence": evidence,
            }
        ]
    }


def script_auth(env: Env, *answers: dict[str, Any]) -> list[list[BaseMessage]]:
    """Answer the AUTH node with the given results in turn, repeating the last one.

    Returns the conversation the model was sent at each answer.
    """
    seen: list[list[BaseMessage]] = []
    other = env.model.answer

    def answer(messages: Sequence[BaseMessage]) -> dict[str, Any]:
        if messages[0].text != "AUTH":
            return other(messages)
        seen.append(list(messages))
        return answers[min(len(seen), len(answers)) - 1]

    env.model.answer = answer
    return seen


def run_auth(env: Env) -> tuple[list[JsonObject], JsonObject]:
    finished = env.engine.start(env.project, load_flow(env.flow_path, SCHEMAS))
    assert finished.status is RunStatus.SUCCEEDED, finished.stop_reason
    saved = env.store.read_node_result(finished.id, "auth")
    assert saved is not None
    return env.store.read_messages(finished.id, "auth"), saved


def shape(message: BaseMessage) -> tuple[Any, ...]:
    calls = (
        [(c["id"], c["name"], c["args"]) for c in message.tool_calls]
        if isinstance(message, AIMessage)
        else None
    )
    if isinstance(message, ToolMessage):
        return (type(message), message.text, message.tool_call_id, message.name)
    return (type(message), message.text, calls)


def open_calls(messages: Sequence[BaseMessage]) -> list[str]:
    pending: list[str] = []
    for message in messages:
        if isinstance(message, AIMessage):
            pending += [str(c["id"]) for c in message.tool_calls]
        elif isinstance(message, ToolMessage) and message.tool_call_id in pending:
            pending.remove(message.tool_call_id)
    return pending


def answered_by(messages: Sequence[BaseMessage]) -> list[str]:
    return [m.tool_call_id for m in messages if isinstance(m, ToolMessage)]


def line(role: str, content: str = "", **more: Any) -> JsonObject:
    return {"role": role, "content": content, "at": "2026-11-23T00:00:00+00:00", **more}


def call(call_id: str, name: str = "grep", **args: Any) -> JsonObject:
    return {"id": call_id, "name": name, "args": args}


def test_a_conversation_with_tool_use_rebuilds_to_what_the_model_was_sent(env: Env) -> None:
    seen = script_auth(env, endpoint_auth(0))

    lines, _ = run_auth(env)

    [sent] = seen
    rebuilt = rebuild_conversation(lines[:-1])
    assert [shape(m) for m in rebuilt] == [shape(m) for m in sent]
    assert [type(m) for m in rebuilt[:4]] == [SystemMessage, HumanMessage, AIMessage, ToolMessage]
    assert isinstance(rebuilt[2], AIMessage)
    assert rebuilt[2].tool_calls[0]["name"] == "grep"
    assert rebuilt[3].name == "grep"


def test_review_feedback_rebuilds_as_the_output_of_the_call_it_answered(env: Env) -> None:
    seen = script_auth(env, endpoint_auth(1), endpoint_auth(0))

    lines, _ = run_auth(env)

    rebuilt = rebuild_conversation(lines[:-1])
    assert [shape(m) for m in rebuilt] == [shape(m) for m in seen[-1]]
    feedback = rebuilt[-1]
    assert "endpoints[0].evidence[1]" in feedback.text
    if env.model.structured_output is StructuredOutput.STRICT_TOOL:
        assert isinstance(feedback, ToolMessage)
        assert feedback.tool_call_id == "final"
    else:
        assert type(feedback) is HumanMessage


def test_an_output_with_no_stored_call_rebuilds_as_a_person_message() -> None:
    lines = [
        line("system", "PROMPT"),
        line("assistant", "", tool_calls=[call("c1", pattern="x")]),
        line("tool", "found", tool_call_id="c1"),
        line("muninn", "invalid arguments", tool_call_id="c2"),
        line("user", "and this one", tool_call_id="c3"),
    ]

    rebuilt = rebuild_conversation(lines)

    assert [type(m) for m in rebuilt] == [
        SystemMessage,
        AIMessage,
        ToolMessage,
        HumanMessage,
        HumanMessage,
    ]
    assert [m.text for m in rebuilt[3:]] == ["invalid arguments", "and this one"]


def test_a_person_line_with_no_call_id_rebuilds_as_a_person_message() -> None:
    rebuilt = rebuild_conversation([line("user", "why?"), line("muninn", "pass 1 of 2")])

    assert [(type(m), m.text) for m in rebuilt] == [
        (HumanMessage, "why?"),
        (HumanMessage, "pass 1 of 2"),
    ]


def test_a_line_with_another_role_names_the_role() -> None:
    with pytest.raises(UnknownRoleError, match="narrator"):
        rebuild_conversation([line("system", "PROMPT"), line("narrator", "once upon a time")])


def test_the_saved_result_line_closes_the_open_final_call_or_is_a_person_message(
    env: Env,
) -> None:
    script_auth(env, endpoint_auth(0))
    lines, saved = run_auth(env)
    rebuilt = rebuild_conversation(lines)

    [notice] = saved_result_notice(rebuilt, saved, AUTH_TOOLS)

    if env.model.structured_output is StructuredOutput.STRICT_TOOL:
        assert isinstance(notice, ToolMessage)
        assert notice.tool_call_id == "final"
    else:
        assert type(notice) is HumanMessage
    assert open_calls([*rebuilt, notice]) == []


def test_the_line_is_short_when_the_last_answer_is_the_saved_result(env: Env) -> None:
    script_auth(env, endpoint_auth(0))
    lines, saved = run_auth(env)

    [notice] = saved_result_notice(rebuild_conversation(lines), saved, AUTH_TOOLS)

    assert "saved" in notice.text
    assert "/users/v1" not in notice.text


def test_the_line_carries_the_saved_result_when_muninn_kept_an_earlier_answer(env: Env) -> None:
    script_auth(env, endpoint_auth(2), endpoint_auth(1), endpoint_auth(2))
    lines, saved = run_auth(env)
    assert saved == {"schema": "endpoint-auth/1", **endpoint_auth(1)}

    notice = saved_result_notice(rebuild_conversation(lines), saved, AUTH_TOOLS)

    assert open_calls([*rebuild_conversation(lines), *notice]) == []
    [one] = notice
    assert "differs" in one.text
    assert json.loads(one.text.split("\n", 1)[1]) == endpoint_auth(1)


def test_a_saved_result_that_matches_no_answer_is_carried_whatever_the_mode() -> None:
    messages = rebuild_conversation(
        [line("system", "PROMPT"), line("assistant", "Nothing to add.")]
    )
    saved = {"schema": "endpoint-auth/1", "endpoints": []}

    [notice] = saved_result_notice(messages, saved, AUTH_TOOLS)

    assert type(notice) is HumanMessage
    assert json.loads(notice.text.split("\n", 1)[1]) == {"endpoints": []}


def test_the_last_answer_in_json_mode_is_the_last_assistant_text_that_is_a_json_object() -> None:
    answer: dict[str, Any] = {"endpoints": []}
    messages = rebuild_conversation(
        [
            line("system", "PROMPT"),
            line("assistant", json.dumps(answer)),
            line("muninn", "second look"),
            line("assistant", "[1, 2]"),
        ]
    )

    [notice] = saved_result_notice(messages, {"schema": "endpoint-auth/1", **answer}, AUTH_TOOLS)

    assert "differs" not in notice.text


def test_every_open_call_gets_an_output() -> None:
    messages = rebuild_conversation(
        [
            line("system", "PROMPT"),
            line("assistant", "", tool_calls=[call("a", "grep", pattern="x"), call("b", "Final")]),
            line("tool", "found", tool_call_id="a"),
        ]
    )
    saved = {"schema": "endpoint-auth/1", "endpoints": []}

    notice = saved_result_notice(messages, saved, AUTH_TOOLS)

    assert answered_by(notice) == ["b"]
    assert open_calls([*messages, *notice]) == []

    two_open = rebuild_conversation(
        [line("assistant", "", tool_calls=[call("a", "Final"), call("b", "Final")])]
    )
    notice = saved_result_notice(two_open, saved, AUTH_TOOLS)

    assert answered_by(notice) == ["a", "b"]
    assert "saved" in notice[0].text
    assert notice[0].text != notice[1].text
    assert open_calls([*two_open, *notice]) == []


def test_after_a_chat_reply_the_line_points_at_the_structured_answer_and_not_the_reply() -> None:
    saved: JsonObject = {"schema": "endpoints/2", "endpoints": []}
    messages: list[BaseMessage] = [
        SystemMessage("PROMPT"),
        AIMessage(
            content="",
            tool_calls=[
                {"id": "final", "name": "Endpoints", "args": {"endpoints": []}, "type": "tool_call"}
            ],
        ),
        ToolMessage(content="saved", tool_call_id="final"),
        HumanMessage("why is the list empty?"),
        AIMessage("Because the service serves no HTTP endpoint."),
    ]

    [notice] = saved_result_notice(messages, saved, ["read_file"])

    assert isinstance(notice, HumanMessage)
    assert "last structured answer" in notice.text
    assert "your last answer" not in notice.text
    assert json.dumps({"endpoints": []}) not in notice.text
