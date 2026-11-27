from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import ScriptedChatModel, provider_for, text
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.core.flow import AgentNode, load_flow
from muninn.core.models import NodeStatus, Project, RunStatus
from muninn.core.results import Endpoints
from muninn.flow.agent import AgentTask, give_result_again
from muninn.flow.ports import StructuredOutput
from muninn.flow.runner import Engine
from muninn.flow.transcript import Transcript
from sample_prices import sample_price, sample_prices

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


def auth_entry(path: str, *, past_the_end: bool = False) -> dict[str, Any]:
    return {
        "method": "GET",
        "path": path,
        "access": "authenticated",
        "reason": "token_required guards the route",
        "found_by": "agent",
        "evidence": [{"file": "api_views/users.py", "line": 90 if past_the_end else 1}],
    }


def routes(*numbers: int, bad: Collection[int] = ()) -> dict[str, Any]:
    """An AUTH answer with `/users/v<number>` for each number; a `bad` one cites a missing line."""
    return {
        "endpoints": [
            auth_entry(f"/users/v{number}", past_the_end=number in bad) for number in numbers
        ]
    }


def listed(path: str, summary: str = "Returns the user.", lines: Sequence[int] = (1,)) -> Any:
    return {
        "method": "GET",
        "path": path,
        "summary": summary,
        "evidence": [{"file": "api_views/users.py", "line": line} for line in lines],
        "parameters": [],
        "request_body": None,
    }


def found(line: int, title: str = "SQL injection") -> dict[str, Any]:
    return {
        "title": title,
        "kind": "injection",
        "cwe": 89,
        "location": {"file": "api_views/users.py", "line": line},
        "endpoint": None,
        "reason": "The query is built from the request.",
        "evidence": [],
    }


def use_flow(env: Env, *nodes: tuple[str, str]) -> None:
    """Run `env` on a flow of agent nodes (id, result schema). A node's prompt is its id in caps."""
    directory = env.flow_path.parent
    lines = ["name: demo", "model: codex:scripted", "nodes:"]
    for node_id, output in nodes:
        (directory / "prompts" / f"{node_id}.md").write_text(node_id.upper(), encoding="utf-8")
        lines += [
            f"  - id: {node_id}",
            "    kind: agent",
            f"    prompt: prompts/{node_id}.md",
            f"    output: {output}",
        ]
    env.flow_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def script(env: Env, prompt: str, *answers: dict[str, Any]) -> list[list[BaseMessage]]:
    """Answer the node with this prompt with the given results in turn, repeating the last one.

    Returns the conversation the model saw at each answer.
    """
    seen: list[list[BaseMessage]] = []
    other = env.model.answer

    def answer(messages: Sequence[BaseMessage]) -> dict[str, Any]:
        if messages[0].text != prompt:
            return other(messages)
        seen.append(list(messages))
        return answers[min(len(seen), len(answers)) - 1]

    env.model.answer = answer
    return seen


def script_auth(env: Env, *answers: dict[str, Any]) -> list[list[BaseMessage]]:
    return script(env, "AUTH", *answers)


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


def test_an_answer_with_only_the_corrected_entry_leaves_the_full_list_in_place(env: Env) -> None:
    seen = script_auth(env, routes(0, 1, 2, 3, bad={1}), routes(1))

    run_id = run(env)

    assert env.store.read_node_result(run_id, "auth") == {
        "schema": "endpoint-auth/1",
        **routes(0, 1, 2, 3),
    }
    assert env.store.read_node_issues(run_id, "auth") == []
    assert len(seen) == 2


def test_a_full_answer_after_a_partial_answer_that_still_has_an_issue_is_kept(env: Env) -> None:
    seen = script_auth(env, routes(0, 1, 2, 3, bad={1}), routes(1, bad={1}), routes(0, 1, 2, 3))

    run_id = run(env)

    assert env.store.read_node_result(run_id, "auth") == {
        "schema": "endpoint-auth/1",
        **routes(0, 1, 2, 3),
    }
    assert env.store.read_node_issues(run_id, "auth") == []
    assert len(seen) == 3


def test_an_answer_that_drops_only_the_flagged_entry_is_accepted_as_it_is(env: Env) -> None:
    seen = script_auth(env, routes(0, 1, 2, 3, bad={1}), routes(0, 2, 3))

    run_id = run(env)

    assert len(seen) == 2
    assert env.store.read_node_result(run_id, "auth") == {
        "schema": "endpoint-auth/1",
        **routes(0, 2, 3),
    }
    assert env.store.read_node_issues(run_id, "auth") == []


def test_an_answer_that_drops_a_repeated_endpoint_is_accepted_as_it_is(env: Env) -> None:
    repeated = {"endpoints": [*routes(0, 1)["endpoints"], auth_entry("/users/v1")]}
    seen = script_auth(env, repeated, routes(0, 1))

    run_id = run(env)

    assert "endpoints[2]: GET /users/v1 repeats endpoints[1]" in seen[1][-1].text
    assert len(seen) == 2
    assert env.store.read_node_result(run_id, "auth") == {
        "schema": "endpoint-auth/1",
        **routes(0, 1),
    }
    assert env.store.read_node_issues(run_id, "auth") == []


def test_an_answer_that_leaves_out_nothing_gets_the_plain_review_message(env: Env) -> None:
    seen = script_auth(env, routes(0, 1, bad={0}), routes(0, 1, bad={0}))

    run(env)

    assert seen[1][-1].text.startswith("muninn checked the result against the project source")


def test_a_later_answer_that_lacks_the_listed_route_keeps_the_routes_it_gave_before(
    env: Env,
) -> None:
    use_flow(env, ("endpoints", "endpoints"), ("auth", "endpoint-auth"))
    script(env, "ENDPOINTS", {"endpoints": [listed("/users/v9")]})
    seen = script_auth(env, routes(1, 2, 3), routes(9))

    run_id = run(env)

    assert "the endpoints result lists GET /users/v9" in seen[1][-1].text
    assert len(seen) == 2
    assert env.store.read_node_result(run_id, "auth") == {
        "schema": "endpoint-auth/1",
        **routes(1, 2, 3, 9),
    }
    assert env.store.read_node_issues(run_id, "auth") == []


def test_an_empty_answer_after_a_review_keeps_the_entries_that_passed(env: Env) -> None:
    use_flow(env, ("endpoints", "endpoints"))
    past_the_end = listed("/users/v2", lines=(90, 91, 92))
    seen = script(
        env,
        "ENDPOINTS",
        {"endpoints": [listed("/users/v0"), listed("/users/v1"), past_the_end]},
        {"endpoints": []},
    )

    run_id = run(env)

    assert len(seen) == 2
    assert env.store.read_node_result(run_id, "endpoints") == {
        "schema": "endpoints/2",
        "endpoints": [listed("/users/v0"), listed("/users/v1")],
    }
    assert env.store.read_node_issues(run_id, "endpoints") == []


def test_the_message_after_a_partial_answer_that_still_has_an_issue_names_what_was_put_back(
    env: Env,
) -> None:
    seen = script_auth(env, routes(0, 1, 2, 3, bad={1}), routes(1, bad={1}))

    run_id = run(env)

    assert len(seen) == 3
    assert seen[2][-1].text.startswith(
        "Your last answer left out 3 entries of your earlier answer that had passed muninn's "
        "checks. muninn put them back in the order of your earlier answer, and the positions "
        "below count in the merged result.\n"
        "muninn checked the result against the project source and found these issues:\n"
        "- endpoints[1].evidence[0]: line 90 is past the end"
    )
    assert env.store.read_node_result(run_id, "auth") == {
        "schema": "endpoint-auth/1",
        **routes(0, 1, 2, 3, bad={1}),
    }
    [issue] = env.store.read_node_issues(run_id, "auth")
    assert issue["where"] == "endpoints[1].evidence[0]"


def test_an_empty_endpoints_answer_goes_back_and_the_filled_one_is_saved(env: Env) -> None:
    use_flow(env, ("endpoints", "endpoints"))
    seen = script(env, "ENDPOINTS", {"endpoints": []}, {"endpoints": [listed("/users/v0")]})

    run_id = run(env)

    assert len(seen) == 2
    assert env.store.read_node_result(run_id, "endpoints") == {
        "schema": "endpoints/2",
        "endpoints": [listed("/users/v0")],
    }
    assert env.store.read_node_issues(run_id, "endpoints") == []
    reviews = [
        m
        for m in env.store.read_messages(run_id, "endpoints")
        if m["role"] == "muninn" and "lists no endpoint" in m["content"]
    ]
    assert len(reviews) == 1


def test_a_service_that_gives_the_empty_endpoints_list_every_time_still_succeeds(env: Env) -> None:
    use_flow(env, ("endpoints", "endpoints"))
    seen = script(env, "ENDPOINTS", {"endpoints": []})

    run_id = run(env)

    assert len(seen) == 3
    assert env.store.read_node_result(run_id, "endpoints") == {
        "schema": "endpoints/2",
        "endpoints": [],
    }
    [issue] = env.store.read_node_issues(run_id, "endpoints")
    assert issue["where"] == "endpoints"
    assert "lists no endpoint" in issue["message"]


def test_a_passing_endpoint_the_later_answer_repeats_reworded_is_not_duplicated(env: Env) -> None:
    use_flow(env, ("endpoints", "endpoints"))
    seen = script(
        env,
        "ENDPOINTS",
        {"endpoints": [listed("/users/v0"), listed("/users/v1", lines=(90,))]},
        {"endpoints": [listed("/users/v0", "Gives back one user."), listed("/users/v1")]},
    )

    run_id = run(env)

    assert len(seen) == 2
    assert env.store.read_node_result(run_id, "endpoints") == {
        "schema": "endpoints/2",
        "endpoints": [listed("/users/v0", "Gives back one user."), listed("/users/v1")],
    }


def test_a_passing_finding_the_later_answer_repeats_with_a_new_title_is_not_duplicated(
    env: Env,
) -> None:
    use_flow(env, ("vulnerabilities", "findings"))
    seen = script(
        env,
        "VULNERABILITIES",
        {"findings": [found(1), found(90)]},
        {"findings": [found(1, "SQL injection in the user query"), found(2)]},
    )

    run_id = run(env)

    assert len(seen) == 2
    assert env.store.read_node_result(run_id, "vulnerabilities") == {
        "schema": "findings/1",
        "findings": [found(1, "SQL injection in the user query"), found(2)],
    }
    assert env.store.read_node_issues(run_id, "vulnerabilities") == []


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


def say(env: Env, prompt: str, message: str) -> None:
    """Make the node with this prompt end its tool use with `message`."""
    other = env.model.respond

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        return text(message) if messages[0].text == prompt else other(messages)

    env.model.respond = respond


def named(count: int) -> str:
    return "Every endpoint I found:\n" + "\n".join(f"- GET /users/v{n}" for n in range(count))


def routes_listed(count: int) -> dict[str, Any]:
    return {"endpoints": [listed(f"/users/v{n}") for n in range(count)]}


def endpoints_flow(env: Env, said: int) -> None:
    use_flow(env, ("endpoints", "endpoints"))
    say(env, "ENDPOINTS", named(said))


def test_a_short_endpoints_answer_after_a_longer_message_goes_back_and_the_full_one_is_kept(
    env: Env,
) -> None:
    endpoints_flow(env, 12)
    seen = script(env, "ENDPOINTS", routes_listed(3), routes_listed(12))

    run_id = run(env)

    assert len(seen) == 2
    assert "names 12 endpoints" in seen[1][-1].text
    assert "9 of them are missing" in seen[1][-1].text
    assert env.store.read_node_result(run_id, "endpoints") == {
        "schema": "endpoints/2",
        **routes_listed(12),
    }
    assert env.store.read_node_issues(run_id, "endpoints") == []


def test_a_model_that_answers_short_every_time_keeps_a_result_with_the_issue_and_does_not_fail(
    env: Env,
) -> None:
    endpoints_flow(env, 12)
    seen = script(env, "ENDPOINTS", routes_listed(3))

    run_id = run(env)

    assert len(seen) == 3
    assert env.store.read_node_result(run_id, "endpoints") == {
        "schema": "endpoints/2",
        **routes_listed(3),
    }
    [issue] = env.store.read_node_issues(run_id, "endpoints")
    assert issue["where"] == "endpoints"
    assert "names 12 endpoints" in issue["message"]


def test_a_full_first_endpoints_answer_gets_no_send_back(env: Env) -> None:
    endpoints_flow(env, 12)
    seen = script(env, "ENDPOINTS", routes_listed(12))

    run_id = run(env)

    assert len(seen) == 1
    assert env.store.read_node_issues(run_id, "endpoints") == []


def test_an_empty_endpoints_answer_after_a_longer_message_gets_only_the_empty_issue(
    env: Env,
) -> None:
    endpoints_flow(env, 12)
    script(env, "ENDPOINTS", {"endpoints": []})

    run_id = run(env)

    [issue] = env.store.read_node_issues(run_id, "endpoints")
    assert "lists no endpoint" in issue["message"]


def test_a_message_that_names_nine_endpoints_gives_no_short_list_issue(env: Env) -> None:
    endpoints_flow(env, 9)
    seen = script(env, "ENDPOINTS", routes_listed(1))

    run_id = run(env)

    assert len(seen) == 1
    assert env.store.read_node_issues(run_id, "endpoints") == []


def test_giving_the_result_again_after_a_chat_gives_no_short_list_issue(env: Env) -> None:
    use_flow(env, ("endpoints", "endpoints"))
    script(env, "ENDPOINTS", routes_listed(1))
    run_id = run(env)
    transcript = Transcript(env.store, run_id, "endpoints", sample_price("gpt-5.6-sol"))
    transcript.add("assistant", text(named(12)))
    node = AgentNode(id="endpoints", kind="agent", prompt="ENDPOINTS", output="endpoints")
    task = AgentTask(node, Endpoints, {}, {}, lambda _path: 100)
    env.model.answer = lambda _messages: routes_listed(3)

    answer = give_result_again(task, env.model, transcript, env.model.structured_output)

    assert answer.issues == []
    assert len(answer.result["endpoints"]) == 3


def test_a_tie_of_issues_keeps_the_endpoints_answer_with_more_entries(env: Env) -> None:
    endpoints_flow(env, 12)
    seen = script(env, "ENDPOINTS", {"endpoints": []}, routes_listed(9))

    run_id = run(env)

    assert len(seen) == 3
    assert env.store.read_node_result(run_id, "endpoints") == {
        "schema": "endpoints/2",
        **routes_listed(9),
    }
    [issue] = env.store.read_node_issues(run_id, "endpoints")
    assert "names 12 endpoints" in issue["message"]
