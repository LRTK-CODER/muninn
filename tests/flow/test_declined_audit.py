from collections.abc import Sequence

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from test_running_audit_nodes import (
    BROKEN_JSON,
    UNIT_IDS,
    Env,
    Turn,
    calls,
    complete_writes,
    hunting,
    kind_of,
    ledger_of_run,
    main_reply_to_the_spawn,
    seeded_three,
    spawn_once_then_finish,
    stops_open,
    tool_reply,
)
from test_running_audit_nodes import env as env

from fakes import text
from muninn.core.models import RunStatus, SubagentStatus
from muninn.flow.failed_calls import ModelDeclinedError

MESSAGE = "the model declined the request (category cyber): The request was declined."


def declined_turn(messages: Sequence[BaseMessage]) -> AIMessage:
    reply = AIMessage(
        content="",
        usage_metadata={"input_tokens": 100, "output_tokens": 4, "total_tokens": 104},
    )
    raise ModelDeclinedError(reply, "cyber", "The request was declined.")


def declined_after_the_first_reply(first: str) -> Turn:
    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        if sum(isinstance(message, HumanMessage) for message in messages) == 1:
            return text(first)
        return declined_turn(messages)

    return answer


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


def test_a_declined_call_of_the_summarizer_fails_the_audit_and_is_recorded_as_the_summarizers(
    env: Env,
) -> None:
    respond = env.model.respond

    def declines_the_summary(messages: Sequence[BaseMessage]) -> AIMessage:
        return declined_turn(messages) if kind_of(messages) == "summary" else respond(messages)

    env.model.respond = declines_the_summary
    env.script.main = [
        lambda messages: calls(("read_file", {"path": "/target/app.py"})),
        lambda messages: calls(("read_file", {"path": "/target/db.py"})),
        lambda messages: calls(("read_file", {"path": "/target/app.py"})),
    ]

    run = env.start(summary_trigger_tokens=1)

    assert run.status is RunStatus.FAILED
    assert env.node(run).error == MESSAGE
    assert env.requests("summary") == [], "the declined call of the summarizer gave no reply"
    assert env.sleeps == [], "a declined call is not waited for"
    last = env.store.read_messages(run.id, "audit")[-1]
    assert last["role"] == "assistant"
    assert last["declined"] == {
        "source": "summarization",
        "category": "cyber",
        "explanation": "The request was declined.",
    }


def test_a_declined_call_of_the_main_agent_fails_the_audit_and_is_recorded_once(env: Env) -> None:
    env.script.main = [
        lambda messages: calls(("read_file", {"path": "/target/app.py"})),
        declined_turn,
    ]

    run = env.start()

    assert run.status is RunStatus.FAILED
    assert env.node(run).error == MESSAGE
    assert env.sleeps == [], "a declined call is not waited for"
    lines = env.store.read_messages(run.id, "audit")
    assert ["declined" in line for line in lines].count(True) == 1
    assert lines[-1]["role"] == "assistant"
    assert lines[-1]["declined"] == {
        "source": "agent",
        "category": "cyber",
        "explanation": "The request was declined.",
    }


def test_a_hunter_whose_send_back_call_was_declined_fails_and_its_units_are_planned_again(
    env: Env,
) -> None:
    env.script.sub = declined_after_the_first_reply("not json at all")
    env.script.main = [seeded_three, hunting("hunter-1", "0,1", ["u1", "u2"]), stops_open]

    run = env.start(bookkeeping="muninn")

    [record] = env.store.list_subagents(run.id, "audit")
    assert record.status is SubagentStatus.FAILED
    assert record.error == MESSAGE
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
    last = env.store.read_subagent_messages(run.id, "audit", 1)[-1]
    assert last["role"] == "assistant"
    assert last["declined"] == {
        "source": "agent",
        "category": "cyber",
        "explanation": "The request was declined.",
    }


def test_a_sub_agent_without_units_whose_send_back_call_was_declined_fails(env: Env) -> None:
    env.script.sub = declined_after_the_first_reply(BROKEN_JSON)
    env.script.main = spawn_once_then_finish()

    run = env.start()

    [record] = env.store.list_subagents(run.id, "audit")
    assert record.status is SubagentStatus.FAILED
    assert record.error == MESSAGE
    assert main_reply_to_the_spawn(env).startswith(f"error: the sub-agent failed: {MESSAGE}")


def test_a_declined_final_coverage_critic_fails_the_audit_and_no_second_critic_is_started(
    env: Env,
) -> None:
    reply = AIMessage(
        content="",
        usage_metadata={"input_tokens": 100, "output_tokens": 4, "total_tokens": 104},
    )
    env.script.main = [complete_writes]
    env.script.critic = [
        ModelDeclinedError(reply, "cyber", "The request was declined."),
        "not reached",
    ]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.FAILED
    assert env.node(run).error == MESSAGE
    assert env.script.critic_calls == 1, "a declined critic is not started again"
    critic = env.store.list_subagents(run.id, "audit")[-1]
    assert critic.status is SubagentStatus.FAILED
    assert critic.error == MESSAGE
