from collections.abc import Sequence

from langchain_core.messages import AIMessage, BaseMessage
from test_running_audit_nodes import (
    UNIT_IDS,
    Env,
    hunting,
    ledger_of_run,
    seeded_three,
    stops_open,
    tool_reply,
)
from test_running_audit_nodes import env as env

from muninn.core.models import SubagentStatus
from muninn.flow.failed_calls import ModelDeclinedError

MESSAGE = "the model declined the request (category cyber): The request was declined."


def declined_turn(messages: Sequence[BaseMessage]) -> AIMessage:
    reply = AIMessage(
        content="",
        usage_metadata={"input_tokens": 100, "output_tokens": 4, "total_tokens": 104},
    )
    raise ModelDeclinedError(reply, "cyber", "The request was declined.")


def test_a_sub_agent_whose_call_was_declined_fails_and_its_units_are_planned_again(
    env: Env,
) -> None:
    env.script.sub = declined_turn
    env.script.main = [seeded_three, hunting("hunter-1", "0,1", ["u1", "u2"]), stops_open]

    run = env.start(bookkeeping="muninn")

    [record] = env.store.list_subagents(run.id, "audit")
    assert record.status is SubagentStatus.FAILED
    assert record.error == MESSAGE
    assert (record.model_calls, record.model_retries) == (1, 0)
    assert (record.input_tokens, record.output_tokens) == (100, 4)
    assert env.sleeps == [], "a declined call is not waited for"
    reply = tool_reply(env, 2)
    assert reply.startswith(f"error: the sub-agent failed: {MESSAGE}")
    assert "planned again with no owner" in reply
    ledger = ledger_of_run(env, run)
    for coverage_id in UNIT_IDS[:2]:
        assert (ledger[coverage_id]["status"], ledger[coverage_id]["agent_id"]) == (
            "planned",
            None,
        )


def test_the_record_of_a_declined_sub_agent_ends_with_the_declined_reply(env: Env) -> None:
    env.script.sub = declined_turn
    env.script.main = [seeded_three, hunting("hunter-1", "0,1", ["u1", "u2"]), stops_open]

    run = env.start(bookkeeping="muninn")

    last = env.store.read_subagent_messages(run.id, "audit", 1)[-1]
    assert last["role"] == "assistant"
    assert last["declined"] == {
        "source": "agent",
        "category": "cyber",
        "explanation": "The request was declined.",
    }
    assert last["usage"]["input_tokens"] == 100
    assert last["usage"]["output_tokens"] == 4
