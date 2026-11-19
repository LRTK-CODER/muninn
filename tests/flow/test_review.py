from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import BaseMessage, HumanMessage, ToolMessage

from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import ScriptedChatModel, provider_for
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.core.flow import load_flow
from muninn.core.models import NodeStatus, Project, RunStatus
from muninn.flow.ports import StructuredOutput
from muninn.flow.runner import Engine
from sample_prices import sample_prices

GOOD_LINE = {"file": "api_views/users.py", "line": 1}


@dataclass
class Env:
    store: LocalRunStore
    project: Project
    model: ScriptedChatModel
    engine: Engine
    flow_path: Path
    home: Path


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
            home=muninn_home,
        )


def endpoint_auth(lines_past_the_end: int) -> dict[str, Any]:
    evidence = [GOOD_LINE] + [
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


def many_endpoints(count: int, bad: int = 0) -> dict[str, Any]:
    """An AUTH answer of `count` entries, the first `bad` of which cite a line past the end."""
    return {
        "endpoints": [
            {
                "method": "GET",
                "path": f"/users/v{number}",
                "access": "authenticated",
                "reason": "token_required guards the route",
                "found_by": "agent",
                "evidence": [{"file": "api_views/users.py", "line": 90 if number < bad else 1}],
            }
            for number in range(count)
        ]
    }


def script_auth(env: Env, *answers: dict[str, Any]) -> list[list[BaseMessage]]:
    """Answer AUTH with the given results in turn, repeating the last one.

    Returns the conversation the model saw at each answer.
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


def run(env: Env) -> str:
    finished = env.engine.start(env.project, load_flow(env.flow_path, SCHEMAS))
    assert finished.status is RunStatus.SUCCEEDED, finished.stop_reason
    return finished.id


def issues_file(env: Env, run_id: str, node_id: str) -> Path:
    return env.home / "projects" / "demo" / "runs" / run_id / "nodes" / node_id / "issues.json"


def test_a_result_that_fails_a_check_goes_back_and_the_fixed_one_is_saved(env: Env) -> None:
    seen = script_auth(env, endpoint_auth(1), endpoint_auth(0))

    run_id = run(env)

    assert len(seen) == 2
    assert env.store.read_node_result(run_id, "auth") == {
        "schema": "endpoint-auth/1",
        **endpoint_auth(0),
    }
    assert not issues_file(env, run_id, "auth").exists()
    assert env.store.read_node_issues(run_id, "auth") == []
    messages = env.store.read_messages(run_id, "auth")
    assert [m["role"] for m in messages[-4:]] == ["muninn", "assistant", "muninn", "assistant"]
    assert "endpoints[0].evidence[1]: line 90 is past the end" in messages[-2]["content"]
    [auth] = [n for n in env.store.list_node_runs(run_id) if n.node_id == "auth"]
    assert auth.tool_calls == 1


def test_the_feedback_answers_a_tool_call_as_a_tool_result_and_a_reply_as_a_message(
    env: Env,
) -> None:
    seen = script_auth(env, endpoint_auth(1), endpoint_auth(0))

    run(env)

    feedback = seen[1][-1]
    assert "endpoints[0].evidence[1]" in feedback.text
    if env.model.structured_output is StructuredOutput.STRICT_TOOL:
        assert isinstance(feedback, ToolMessage)
        assert feedback.tool_call_id == "final"
    else:
        assert type(feedback) is HumanMessage


def test_issues_left_after_two_reviews_are_saved_with_the_result_and_passed_on(
    env: Env,
) -> None:
    seen = script_auth(env, endpoint_auth(1))

    run_id = run(env)

    assert len(seen) == 3
    assert env.store.read_node_result(run_id, "auth") == {
        "schema": "endpoint-auth/1",
        **endpoint_auth(1),
    }
    [issue] = env.store.read_node_issues(run_id, "auth")
    assert issue["where"] == "endpoints[0].evidence[1]"
    assert "line 90 is past the end of api_views/users.py" in issue["message"]
    assert issues_file(env, run_id, "auth").exists()
    assert all(
        s is NodeStatus.SUCCEEDED for s in (n.status for n in env.store.list_node_runs(run_id))
    )
    report = env.store.read_messages(run_id, "report")
    assert any(m["role"] == "muninn" and "endpoints[0].evidence[1]" in m["content"] for m in report)


def test_no_line_of_the_review_is_written_as_a_person(env: Env) -> None:
    script_auth(env, endpoint_auth(1))

    run_id = run(env)

    roles = {
        m["role"]
        for node_id in ("list", "auth", "report")
        for m in env.store.read_messages(run_id, node_id)
    }
    assert "muninn" in roles
    assert "user" not in roles


def test_the_answer_with_the_fewest_issues_is_kept(env: Env) -> None:
    script_auth(env, endpoint_auth(2), endpoint_auth(1), endpoint_auth(2))

    run_id = run(env)

    assert env.store.read_node_result(run_id, "auth") == {
        "schema": "endpoint-auth/1",
        **endpoint_auth(1),
    }
    assert len(env.store.read_node_issues(run_id, "auth")) == 1


def test_a_one_entry_answer_does_not_replace_a_full_answer_with_one_issue(env: Env) -> None:
    seen = script_auth(env, many_endpoints(4, bad=1), many_endpoints(1))

    run_id = run(env)

    assert env.store.read_node_result(run_id, "auth") == {
        "schema": "endpoint-auth/1",
        **many_endpoints(4, bad=1),
    }
    [issue] = env.store.read_node_issues(run_id, "auth")
    assert issue["where"] == "endpoints[0].evidence[0]"
    assert len(seen) == 3


def test_a_full_answer_after_a_rejected_one_entry_answer_is_kept(env: Env) -> None:
    seen = script_auth(env, many_endpoints(4, bad=1), many_endpoints(1), many_endpoints(4))

    run_id = run(env)

    assert env.store.read_node_result(run_id, "auth") == {
        "schema": "endpoint-auth/1",
        **many_endpoints(4),
    }
    assert env.store.read_node_issues(run_id, "auth") == []
    assert len(seen) == 3


def test_an_answer_that_drops_only_the_bad_entry_replaces_the_kept_one(env: Env) -> None:
    seen = script_auth(env, many_endpoints(4, bad=1), many_endpoints(3))

    run_id = run(env)

    assert len(seen) == 2
    assert env.store.read_node_result(run_id, "auth") == {
        "schema": "endpoint-auth/1",
        **many_endpoints(3),
    }
    assert env.store.read_node_issues(run_id, "auth") == []


def test_the_message_after_a_rejected_shrink_names_both_counts_and_the_kept_issue(
    env: Env,
) -> None:
    seen = script_auth(env, many_endpoints(4, bad=1), many_endpoints(1), many_endpoints(4))

    run(env)

    message = seen[2][-1].text
    assert "Your last answer has 1 of the 4 entries your earlier answer had." in message
    assert "muninn kept the earlier answer" in message
    assert "Give the full result again, with every entry." in message
    assert "endpoints[0].evidence[0]: line 90 is past the end" in message


def test_an_answer_that_breaks_the_schema_goes_back_for_review(env: Env) -> None:
    seen = script_auth(env, {"unexpected": True}, endpoint_auth(0))

    run_id = run(env)

    assert len(seen) == 2
    assert "does not match endpoint-auth/1" in seen[1][-1].text
    assert env.store.read_node_result(run_id, "auth") == {
        "schema": "endpoint-auth/1",
        **endpoint_auth(0),
    }


def test_resume_keeps_a_node_whose_result_has_issues(env: Env) -> None:
    script_auth(env, endpoint_auth(1))
    env.model.failing.add("REPORT")
    failed = env.engine.start(env.project, load_flow(env.flow_path, SCHEMAS))
    assert failed.status is RunStatus.FAILED
    env.model.failing.clear()
    env.model.calls.clear()

    resumed = env.engine.resume(failed.id)

    assert resumed.status is RunStatus.SUCCEEDED
    assert set(env.model.calls) == {"REPORT"}
    assert len(env.store.read_node_issues(failed.id, "auth")) == 1
    report = env.store.read_messages(failed.id, "report")
    assert any("endpoints[0].evidence[1]" in m["content"] for m in report)
