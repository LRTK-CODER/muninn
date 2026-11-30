from collections.abc import Callable, Sequence

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from test_declined_audit import MESSAGE, declined_turn
from test_hunt_units import agent_of, covers, hunt, start, statuses
from test_hunting_audit import INCOMPLETE, passes_the_validators, writes
from test_running_audit_nodes import (
    SCRIPTS,
    Env,
    ledger_of_run,
    seeded_three,
    stops_open,
    tool_reply,
)
from test_running_audit_nodes import env as running_env  # noqa: F401
from test_verifier_tools import (
    FIRST,
    SECOND,
    THIRD,
    hunted,
    put_records,
    recorded,
    reply_to,
    says_verdict,
    says_verified,
    scripted,
    summary_lines,
    verify,
    verify_records,
)
from test_verifier_tools import start as start_verifiers

from audit_fixtures import needs_node, needs_validation_record
from muninn.core.errors import ModelCallError
from muninn.core.models import RunStatus, SubagentStatus
from muninn.core.results import AuditOutput
from muninn.flow.audit_check import check_audit_output
from muninn.flow.hunters import NO_UNIT, RETRY_NOTE

HUNTER_TAIL = (
    "A unit whose hunter the API declined is deferred with the decline as its reason. muninn "
    "does not start a hunter for it again; plan it again with update_unit only when the task "
    "for it changes."
)
VERIFIER_TAIL = (
    "A verifier the API declined is not run again by muninn: a fresh verifier would be sent the "
    "same task."
)
FAILED = "API call failed: the model is overloaded"


@pytest.fixture
def env(running_env: Env) -> Env:  # noqa: F811
    return running_env


def declines(
    agent: str, *, failing: str | None = None
) -> Callable[[Sequence[BaseMessage]], AIMessage]:
    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        who = agent_of(messages)
        if who == agent:
            return declined_turn(messages)
        if who == failing:
            raise ModelCallError(FAILED)
        return covers(messages)

    return answer


def part_of(reply: str, header: str) -> str:
    [part] = [block for block in reply.split("\n\n") if block.startswith(header)]
    return part


@needs_node
def test_hunt_units_defers_the_unit_of_a_hunter_the_api_declined_and_says_so(env: Env) -> None:
    env.script.sub = declines("hunter-2")
    env.script.main = [seeded_three, hunt(), stops_open]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = tool_reply(env, 2)
    assert part_of(reply, "u2 | hunter-2").splitlines()[1] == (
        f"error: the API declined the call of this hunter: {MESSAGE}; "
        "u2 deferred, since a new hunter would be sent the same task"
    )
    assert "planned again" not in reply
    assert RETRY_NOTE not in reply
    assert reply.splitlines().count(HUNTER_TAIL) == 1
    ledger = ledger_of_run(env, run)
    declined = next(unit for unit in ledger.values() if unit["status"] == "deferred")
    assert declined["agent_id"] is None
    [reason] = declined["unresolved"]
    assert MESSAGE in reason
    assert sorted(statuses(env, run)) == ["covered", "covered", "deferred"]
    records = {sub.agent_id: sub for sub in env.store.list_subagents(run.id, "audit")}
    assert records["hunter-2"].status is SubagentStatus.FAILED
    assert records["hunter-2"].error == MESSAGE
    assert records["hunter-1"].status is SubagentStatus.DONE
    assert records["hunter-3"].status is SubagentStatus.DONE


@needs_node
def test_a_second_call_of_hunt_units_starts_no_hunter_for_the_declined_unit(env: Env) -> None:
    env.script.sub = declines("hunter-2")
    env.script.main = [seeded_three, hunt(), hunt(), stops_open]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert tool_reply(env, 3) == NO_UNIT
    started = [sub.agent_id for sub in env.store.list_subagents(run.id, "audit")]
    assert sorted(name or "" for name in started) == ["hunter-1", "hunter-2", "hunter-3"]
    assert sorted(statuses(env, run)) == ["covered", "covered", "deferred"]


@needs_node
def test_a_declined_hunter_and_a_hunter_that_failed_otherwise_are_told_apart_in_one_reply(
    env: Env,
) -> None:
    env.script.sub = declines("hunter-2", failing="hunter-3")
    env.script.main = [seeded_three, hunt(), stops_open]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = tool_reply(env, 2)
    assert RETRY_NOTE in reply
    assert reply.splitlines().count(HUNTER_TAIL) == 1
    assert "u3 planned again with no owner" in part_of(reply, "u3 | hunter-3")
    assert "planned again" not in part_of(reply, "u2 | hunter-2")
    by_status = {unit["status"]: unit for unit in ledger_of_run(env, run).values()}
    assert by_status["planned"]["agent_id"] is None
    assert by_status["deferred"]["agent_id"] is None
    assert MESSAGE in by_status["deferred"]["unresolved"][0]
    assert sorted(statuses(env, run)) == ["covered", "deferred", "planned"]


@needs_node
def test_an_audit_with_a_unit_deferred_for_a_declined_hunter_ends_with_a_result_that_passes(
    env: Env,
) -> None:
    env.script.sub = declines("hunter-2")
    env.script.main = [
        seeded_three,
        hunt(),
        writes("architecture.md", "REPORT.md", metadata=INCOMPLETE),
    ]

    run = start(env, minutes=10)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    result = AuditOutput.from_json(saved)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", "a time limit")
    assert result.hunting is not None
    assert result.hunting.deferred_units == 0, "a decline is not the hunting time"
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    assert check_audit_output(output, SCRIPTS).problems == []
    passes_the_validators(env, run)
    assert sorted(statuses(env, run)) == ["covered", "covered", "deferred"]


def test_verify_candidates_names_a_verifier_the_api_declined_and_does_not_list_it_for_a_retry(
    env: Env,
) -> None:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        if fingerprint == THIRD:
            return declined_turn(messages)
        return says_verdict(messages, fingerprint)

    scripted(env, verifier=answer)

    run = start_verifiers(env, *hunted(), put_records(needs_validation_record(SECOND)), verify())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = reply_to(env, 4)
    assert reply.splitlines()[0] == "verify_candidates: 2 verifiers ran: 1 applied, 1 declined"
    assert summary_lines(reply)[THIRD][3] == f"declined by the API: the sub-agent failed: {MESSAGE}"
    assert reply.splitlines().count(VERIFIER_TAIL) == 1
    assert "To run a fresh verifier for these" not in reply
    assert "again with only" not in reply


def test_a_declined_verifier_is_left_out_of_the_retry_list_that_names_a_failed_one(
    env: Env,
) -> None:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        if fingerprint == FIRST:
            return declined_turn(messages)
        if fingerprint == THIRD:
            raise ModelCallError(FAILED)
        return says_verdict(messages, fingerprint)

    scripted(env, verifier=answer)

    run = start_verifiers(env, *hunted(), put_records(needs_validation_record(SECOND)), verify())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = reply_to(env, 4)
    assert reply.splitlines()[0] == "verify_candidates: 2 verifiers ran: 1 failed, 1 declined"
    lines = summary_lines(reply)
    assert lines[FIRST][3] == f"declined by the API: the sub-agent failed: {MESSAGE}"
    assert lines[THIRD][3] == f"failed: the sub-agent failed: {FAILED}"
    assert reply.splitlines().count(VERIFIER_TAIL) == 1
    assert (
        f"To run a fresh verifier for these, call verify_candidates again with only: {THIRD}"
        in reply.splitlines()
    )


def test_verify_records_names_a_verifier_the_api_declined_and_does_not_list_it_for_a_retry(
    env: Env,
) -> None:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        if fingerprint == SECOND:
            return declined_turn(messages)
        return says_verified(messages, fingerprint)

    scripted(env, record_verifier=answer)

    run = start_verifiers(env, *recorded(), verify_records())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = reply_to(env, 4)
    assert reply.splitlines()[0] == "verify_records: 2 verifiers ran: 1 verified, 1 declined"
    assert (
        summary_lines(reply)[SECOND][3] == f"declined by the API: the sub-agent failed: {MESSAGE}"
    )
    assert reply.splitlines().count(VERIFIER_TAIL) == 1
    assert "To run a fresh verifier for these" not in reply
