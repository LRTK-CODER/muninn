import json
from collections.abc import Sequence
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from test_running_audit_nodes import (
    UNIT_IDS,
    Env,
    Turn,
    audit_result,
    calls,
    complete_writes,
    critic_reply,
    critic_requests,
    hunter_sub,
    hunting,
    incomplete_writes,
    muninn_messages,
    seeded_three,
    stop,
    tool_reply,
)
from test_running_audit_nodes import env as env
from typer.testing import CliRunner

from audit_fixtures import BILLING_REFS, needs_node, new_unit_arguments
from muninn.cli.app import app
from muninn.core.flow import AuditNode, load_flow, resolve_flow
from muninn.core.models import Run, RunStatus

COMPLETE = json.dumps({"run_status": "complete"})
REASON = "u2 reviewed GET /route-0 in app.py with the router's owner check"
GAP = {
    "surface": "GET /route-0",
    "boundary": "http",
    "subsystem": "router",
    "attack_class": "authorization",
}
runner_cli = CliRunner()


def finished(messages: Sequence[BaseMessage]) -> AIMessage:
    return calls(
        ("write_file", {"path": "/output/architecture.md", "content": "# Architecture\n"}),
        ("write_file", {"path": "/output/REPORT.md", "content": "# Report\n"}),
        ("write_file", {"path": "/output/run-metadata.json", "content": COMPLETE}),
    )


def decline(gap: int = 1, *covered_by: str, reason: str = REASON) -> Turn:
    arguments = {"gap": gap, "covered_by": list(covered_by), "reason": reason}
    return lambda messages: calls(("decline_gap", arguments))


def covered_audit(env: Env, *after: Turn) -> list[Turn]:
    env.script.sub = hunter_sub
    return [seeded_three, hunting("hunter-1", "0,1,2", ["u1", "u2", "u3"]), finished, stop, *after]


def start(env: Env, critic_rounds: int = 1) -> Run:
    return env.start(critic_rounds=critic_rounds, bookkeeping="muninn")


def declined_of(env: Env, run: Run) -> list[dict[str, Any]]:
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    declined: list[dict[str, Any]] = saved["coverage_critic"].get("declined", [])
    return declined


@needs_node
def test_a_gap_declined_with_a_covered_unit_makes_the_next_critic_with_only_that_gap_clean(
    env: Env,
) -> None:
    env.script.main = covered_audit(env, decline(1, "u2"), stop)
    env.script.critic = [critic_reply(missing=1), critic_reply(missing=1)]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(critic_requests(env)) == 2
    [_task, correction] = muninn_messages(env, run)
    assert "decline_gap" in correction, "the correction says how to decline a covered gap"
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("complete", None)
    assert result.coverage_critic is not None
    assert (result.coverage_critic.missing_units, result.coverage_critic.reassign_ids) == (0, 0)


@needs_node
def test_the_next_critic_is_told_the_declined_gap_and_the_units_that_cover_it(env: Env) -> None:
    env.script.main = covered_audit(env, decline(1, "u2"), stop)
    env.script.critic = [critic_reply(missing=1), critic_reply()]

    start(env)

    first, second = (request.messages[1].text for request in critic_requests(env))
    assert REASON not in first
    assert GAP["surface"] not in first
    assert GAP["surface"] in second
    assert REASON in second
    assert second.count(UNIT_IDS[1]) > first.count(UNIT_IDS[1]), (
        "the covering unit is named by its coverage_id beside the ledger"
    )


@needs_node
def test_a_declined_gap_is_in_the_result_and_in_run_show(env: Env) -> None:
    env.script.main = covered_audit(env, decline(1, "u2", "u3"), stop)
    env.script.critic = [critic_reply(missing=1), critic_reply()]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert declined_of(env, run) == [
        {**GAP, "covered_by": [UNIT_IDS[1], UNIT_IDS[2]], "reason": REASON}
    ]
    shown = runner_cli.invoke(app, ["run", "show", run.id])
    assert shown.exit_code == 0, shown.output
    [line] = [line for line in shown.output.splitlines() if line.startswith("Coverage critic")]
    assert "1 gap declined as covered" in line


def add_billing(status: str) -> Turn:
    extra = {} if status == "planned" else {"status": status, "unresolved": ["Not in this run."]}
    unit = new_unit_arguments(BILLING_REFS, **extra)
    return lambda messages: calls(("add_units", {"units": [unit]}))


def defer_billing_and_report(messages: Sequence[BaseMessage]) -> AIMessage:
    fields = {"status": "deferred", "unresolved": ["Not in this run."]}
    return calls(
        ("update_unit", {"unit": "u4", "fields": fields}),
        ("write_file", {"path": "/output/REPORT.md", "content": "# Report, again\n"}),
    )


def report_again(messages: Sequence[BaseMessage]) -> AIMessage:
    return calls(("write_file", {"path": "/output/REPORT.md", "content": "# Report, again\n"}))


@needs_node
@pytest.mark.parametrize(
    ("status", "covered_by", "said", "after"),
    [
        ("planned", "u4", "planned", defer_billing_and_report),
        ("deferred", "u4", "deferred", report_again),
        (None, "u9", "there is no unit u9", None),
    ],
)
def test_a_decline_that_names_a_unit_that_does_not_cover_is_refused_with_the_reason(
    env: Env, status: str | None, covered_by: str, said: str, after: Turn | None
) -> None:
    refused = decline(1, covered_by)
    turns = [] if status is None else [add_billing(status)]
    turns += [refused] if after is None else [refused, after]
    env.script.main = covered_audit(env, *turns, stop)
    env.script.critic = [critic_reply(missing=1), critic_reply()]

    run = start(env)

    reply = tool_reply(env, env.script.main.index(refused) + 1)
    assert reply.startswith("error:"), reply
    assert said in reply
    assert "covered or candidate" in reply
    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert declined_of(env, run) == []


@needs_node
def test_a_decline_before_any_critic_reply_was_sent_back_is_refused(env: Env) -> None:
    env.script.sub = hunter_sub
    env.script.main = [
        seeded_three,
        hunting("hunter-1", "0,1,2", ["u1", "u2", "u3"]),
        decline(1, "u2"),
        finished,
        stop,
    ]
    env.script.critic = [critic_reply()]

    run = start(env)

    reply = tool_reply(env, 3)
    assert reply.startswith("error:"), reply
    assert run.status is RunStatus.SUCCEEDED, run.stop_reason


def bundled_critic_rounds() -> int:
    [node] = load_flow(resolve_flow("audit")).nodes
    assert isinstance(node, AuditNode)
    return node.critic_rounds


def test_with_the_bundled_rounds_a_critic_not_clean_twice_ends_the_audit_incomplete(
    env: Env,
) -> None:
    env.script.main = [complete_writes, stop, complete_writes, stop, incomplete_writes, stop]
    env.script.critic = [critic_reply(missing=1), critic_reply(missing=2)]

    run = env.start(critic_rounds=bundled_critic_rounds())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(critic_requests(env)) == 2, "the critic runs twice and no more"
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == (
        "incomplete",
        "coverage_critic_not_clean",
    )


def reassign_covering_unit(messages: Sequence[BaseMessage]) -> AIMessage:
    return calls(("reassign_unit", {"unit": "u2", "reason": "the route needs a second look"}))


def defer_covering_unit_and_report(messages: Sequence[BaseMessage]) -> AIMessage:
    fields = {"status": "deferred", "unresolved": ["Not in this run."]}
    return calls(
        ("update_unit", {"unit": "u2", "fields": fields}),
        ("write_file", {"path": "/output/REPORT.md", "content": "# Report, again\n"}),
    )


def finish_incomplete(messages: Sequence[BaseMessage]) -> AIMessage:
    metadata = json.dumps(
        {"run_status": "incomplete", "incomplete_reason": "coverage_critic_not_clean"}
    )
    return calls(("write_file", {"path": "/output/run-metadata.json", "content": metadata}))


@needs_node
def test_a_decline_does_not_count_once_its_covering_unit_is_reassigned(env: Env) -> None:
    env.script.main = covered_audit(
        env,
        decline(1, "u2"),
        reassign_covering_unit,
        defer_covering_unit_and_report,
        stop,
        finish_incomplete,
        stop,
    )
    env.script.critic = [critic_reply(missing=1), critic_reply(missing=1)]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(critic_requests(env)) == 2
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == (
        "incomplete",
        "coverage_critic_not_clean",
    )
    assert result.coverage_critic is not None
    assert result.coverage_critic.missing_units == 1
    assert declined_of(env, run) == []
    second = critic_requests(env)[1].messages[1].text
    assert REASON not in second, (
        "a decline whose covering unit left the ledger's coverage is dropped"
    )


@needs_node
def test_a_critic_reply_that_only_repeats_a_declined_gap_and_gives_no_reassign_list_is_not_clean(
    env: Env,
) -> None:
    units = json.loads(critic_reply(missing=1))["missing_units"]
    without_reassign = json.dumps({"missing_units": units})
    env.script.main = covered_audit(env, decline(1, "u2"), stop)
    env.script.critic = [critic_reply(missing=1), without_reassign, without_reassign]

    run = start(env)

    assert run.status is RunStatus.FAILED
    assert env.script.critic_calls == 3, "the critic is asked again once, as for any unusable reply"
    node = env.node(run)
    assert node.error is not None
    assert "no readable reply twice" in node.error


@needs_node
def test_the_last_message_names_the_missing_units_that_repeat_a_declined_gap(env: Env) -> None:
    env.script.main = covered_audit(env, decline(1, "u2"), stop, finish_incomplete, stop)
    env.script.critic = [critic_reply(missing=1), critic_reply(missing=2)]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_task, _correction, last] = muninn_messages(env, run)
    assert "Missing units 1 repeat a gap you declined" in last
    assert "coverage_critic_not_clean" in last


def test_a_reason_with_a_lone_surrogate_reaches_the_next_critic_escaped(env: Env) -> None:
    env.script.main = covered_audit(env, decline(1, "u2", reason="covered \ud800 here"), stop)
    env.script.critic = [critic_reply(missing=1), critic_reply()]

    start(env)

    second = critic_requests(env)[1].messages[1].text
    assert "\\ud800" in second
    assert "\ud800" not in second


def test_a_decline_after_the_last_critic_message_is_refused(env: Env) -> None:
    late = decline(1, "u2")
    env.script.main = covered_audit(env, decline(1, "u2"), stop, late, finish_incomplete, stop)
    env.script.critic = [critic_reply(missing=1), critic_reply(missing=2)]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert tool_reply(env, env.script.main.index(late) + 1).startswith("error:")
