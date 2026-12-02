import json
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from langchain_core.exceptions import ContextOverflowError
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool

from fake_api import (
    FakeApi,
    anthropic_reply,
    anthropic_text_reply,
    failure_reply,
    fake_api,
    openai_failed_reply,
    openai_text_reply,
)
from fake_codex import Reply
from fakes import ScriptedChatModel, text, tool_call
from muninn.adapters.agent_engine import (
    SUMMARY_KEPT_MESSAGES,
    SUMMARY_TRIGGER_TOKENS,
    LangChainAgentEngine,
)
from muninn.adapters.api import ApiProvider
from muninn.adapters.model_retry import RETRY_WAITS, ResponseFailedError
from muninn.core.errors import BudgetReachedError, ModelCallError, UsageLimitError
from muninn.core.flow import ModelSpec
from muninn.core.models import Billing
from muninn.core.pricing import Price, Rates
from muninn.flow.allowance import Allowance
from muninn.flow.audit import _Meter
from muninn.flow.ports import AgentConversation, AgentSpec, CallSource, ChatModel, RetryNotice
from muninn.flow.transcript import Transcript
from traced_memory import kept_by

INSTRUCTIONS = "You are the scripted agent."
INNER = "You are the inner agent."


@dataclass
class Heard:
    conversation: str
    source: CallSource
    event: str
    messages: list[BaseMessage]


@dataclass
class Retry:
    conversation: str
    source: CallSource
    error: Exception
    attempt: int
    attempts: int
    wait: float


@dataclass
class Recorder:
    """A ModelCalls that keeps what it heard and can refuse a call."""

    refuse: Callable[[str, CallSource], bool] = lambda conversation, source: False
    heard: list[Heard] = field(default_factory=list)
    retries: list[Retry] = field(default_factory=list)
    declinations: list[tuple[str, CallSource, ModelCallError]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def starting(self, conversation: str, source: CallSource, sent: Sequence[BaseMessage]) -> None:
        with self.lock:
            self.heard.append(Heard(conversation, source, "starting", list(sent)))
        if self.refuse(conversation, source):
            raise BudgetReachedError(f"refused a {source} call of {conversation}")

    def finished(self, conversation: str, source: CallSource, received: AIMessage) -> None:
        with self.lock:
            self.heard.append(Heard(conversation, source, "finished", [received]))

    def replied(self, conversation: str, reply: ToolMessage) -> None:
        with self.lock:
            self.heard.append(Heard(conversation, CallSource.AGENT, "replied", [reply]))

    def retrying(self, conversation: str, notice: RetryNotice) -> None:
        with self.lock:
            self.retries.append(
                Retry(
                    conversation,
                    notice.source,
                    notice.error,
                    notice.attempt,
                    notice.attempts,
                    notice.wait,
                )
            )

    def cost_unknown(self, conversation: str) -> None:
        pass

    def declined(self, conversation: str, source: CallSource, error: ModelCallError) -> None:
        with self.lock:
            self.declinations.append((conversation, source, error))

    def count(self, event: str, source: CallSource = CallSource.AGENT) -> int:
        return sum(1 for each in self.heard if each.event == event and each.source is source)


def chat(model: ScriptedChatModel) -> ChatModel:
    return ChatModel(model=model, billing=Billing.API)


def unused(messages: Sequence[BaseMessage]) -> dict[str, object]:
    raise AssertionError("no structured answer is asked for")


def echo_tool() -> BaseTool:
    def echo(word: str) -> str:
        return f"echo {word}"

    return StructuredTool.from_function(func=echo, name="echo", description="Echo a word.")


def tool_results(messages: Sequence[BaseMessage]) -> list[str]:
    return [message.text for message in messages if isinstance(message, ToolMessage)]


def is_summary_request(messages: Sequence[BaseMessage]) -> bool:
    return not isinstance(messages[0], SystemMessage)


def test_the_model_gets_exactly_the_given_tools_and_instructions() -> None:
    model = ScriptedChatModel(respond=lambda messages: text("done"), answer=unused)
    spec = AgentSpec("main", chat(model), INSTRUCTIONS, [echo_tool()])

    reply = LangChainAgentEngine().open(spec, Recorder()).send("Start.")

    [request] = model.requests
    assert reply == "done"
    assert request.tools == ("echo",)
    assert [(type(message), message.text) for message in request.messages] == [
        (SystemMessage, INSTRUCTIONS),
        (HumanMessage, "Start."),
    ]


def test_a_conversation_of_more_than_thirty_calls_runs_to_its_end() -> None:
    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        done = len(tool_results(messages))
        return (
            text("all echoed") if done == 35 else tool_call("echo", {"word": str(done)}, f"c{done}")
        )

    model = ScriptedChatModel(respond=respond, answer=unused)
    recorder = Recorder()
    spec = AgentSpec("main", chat(model), INSTRUCTIONS, [echo_tool()])

    reply = LangChainAgentEngine().open(spec, recorder).send("Echo 35 words.")

    assert reply == "all echoed"
    assert len(model.requests) == 36
    assert recorder.count("starting") == recorder.count("finished") == 36
    assert tool_results(model.requests[-1].messages) == [f"echo {n}" for n in range(35)]


def test_a_second_message_reaches_the_model_with_the_earlier_context() -> None:
    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        if not tool_results(messages):
            return tool_call("echo", {"word": "first"})
        return text(f"reply {len(model.requests) + 1}")

    model = ScriptedChatModel(respond=respond, answer=unused)
    conversation = LangChainAgentEngine().open(
        AgentSpec("main", chat(model), INSTRUCTIONS, [echo_tool()]), Recorder()
    )

    first = conversation.send("First question.")
    second = conversation.send("Second question.")

    assert (first, second) == ("reply 2", "reply 3")
    sent = model.requests[-1].messages
    assert [type(message).__name__ for message in sent] == [
        "SystemMessage",
        "HumanMessage",
        "AIMessage",
        "ToolMessage",
        "AIMessage",
        "HumanMessage",
    ]
    assert [sent[1].text, sent[3].text, sent[4].text, sent[5].text] == [
        "First question.",
        "echo first",
        "reply 2",
        "Second question.",
    ]


def test_a_refused_call_never_reaches_the_model_and_stops_the_conversation() -> None:
    model = ScriptedChatModel(respond=lambda messages: text("done"), answer=unused)
    recorder = Recorder(refuse=lambda conversation, source: True)
    conversation = LangChainAgentEngine().open(
        AgentSpec("main", chat(model), INSTRUCTIONS, []), recorder
    )

    with pytest.raises(BudgetReachedError, match="refused a agent call of main"):
        conversation.send("Start.")

    assert model.requests == []
    assert recorder.count("finished") == 0


def test_every_call_reports_what_it_sent_and_what_came_back() -> None:
    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        return text("done") if tool_results(messages) else tool_call("echo", {"word": "a"})

    model = ScriptedChatModel(respond=respond, answer=unused)
    recorder = Recorder()

    LangChainAgentEngine().open(
        AgentSpec("main", chat(model), INSTRUCTIONS, [echo_tool()]), recorder
    ).send("Start.")

    starts = [each.messages for each in recorder.heard if each.event == "starting"]
    replies = [each.messages[0] for each in recorder.heard if each.event == "finished"]
    assert starts == [request.messages for request in model.requests]
    assert [reply.id for reply in replies] == [request.reply.id for request in model.requests]
    assert {each.conversation for each in recorder.heard} == {"main"}


def test_a_conversation_opened_inside_a_tool_reports_only_to_its_own_name() -> None:
    engine = LangChainAgentEngine()
    recorder = Recorder()

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        if messages[0].text == INNER:
            return text("inner answer")
        if tool_results(messages):
            return text("outer done")
        return tool_call("ask_inner", {"question": "why"})

    model = ScriptedChatModel(respond=respond, answer=unused)

    def ask_inner(question: str) -> str:
        inner = engine.open(AgentSpec("sub-1", chat(model), INNER, []), recorder)
        return inner.send(question)

    tool = StructuredTool.from_function(func=ask_inner, name="ask_inner", description="Ask.")
    outer = engine.open(AgentSpec("main", chat(model), INSTRUCTIONS, [tool]), recorder)

    assert outer.send("Start.") == "outer done"
    assert len(model.requests) == 3
    assert [(each.conversation, each.event) for each in recorder.heard] == [
        ("main", "starting"),
        ("main", "finished"),
        ("sub-1", "starting"),
        ("sub-1", "finished"),
        ("main", "replied"),
        ("main", "starting"),
        ("main", "finished"),
    ]


def summarizing_model() -> ScriptedChatModel:
    agent_calls: list[int] = []

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        if is_summary_request(messages):
            return text("SUMMARY of the echoes")
        agent_calls.append(len(agent_calls))
        done = len(agent_calls) - 1
        return text("finished") if done >= 4 else tool_call("echo", {"word": "w"}, f"c{done}")

    return ScriptedChatModel(respond=respond, answer=unused)


def test_summarizer_calls_are_reported_as_summarization_of_the_same_conversation() -> None:
    model = summarizing_model()
    recorder = Recorder()
    engine = LangChainAgentEngine(summary_trigger_tokens=1, summary_kept_messages=2)

    reply = engine.open(AgentSpec("main", chat(model), INSTRUCTIONS, [echo_tool()]), recorder).send(
        "Echo four words."
    )

    summaries = [request for request in model.requests if is_summary_request(request.messages)]
    assert reply == "finished"
    assert summaries
    assert recorder.count("starting", CallSource.SUMMARIZATION) == len(summaries)
    assert recorder.count("finished", CallSource.SUMMARIZATION) == len(summaries)
    assert recorder.count("finished") == len(model.requests) - len(summaries)
    assert {each.conversation for each in recorder.heard} == {"main"}
    later = model.requests[-1].messages
    assert any("SUMMARY of the echoes" in message.text for message in later)


def summaries_made_with(
    model_trigger: int | None, engine_trigger: int
) -> tuple[str, int, ScriptedChatModel]:
    model = summarizing_model()
    chat_model = ChatModel(model=model, billing=Billing.API, summary_trigger_tokens=model_trigger)
    engine = LangChainAgentEngine(summary_trigger_tokens=engine_trigger, summary_kept_messages=2)
    recorder = Recorder()

    reply = engine.open(AgentSpec("main", chat_model, INSTRUCTIONS, [echo_tool()]), recorder).send(
        "Echo four words."
    )

    return reply, recorder.count("starting", CallSource.SUMMARIZATION), model


def test_a_model_that_names_a_later_trigger_than_the_engine_is_not_summarized_below_it() -> None:
    reply, summaries, model = summaries_made_with(model_trigger=10_000_000, engine_trigger=1)

    assert reply == "finished"
    assert summaries == 0, "the engine's own trigger was used although the model names one"
    assert not any(is_summary_request(request.messages) for request in model.requests)


def test_a_model_that_names_a_trigger_is_summarized_above_it_when_the_engine_waits_longer() -> None:
    reply, summaries, model = summaries_made_with(model_trigger=1, engine_trigger=10_000_000)

    assert reply == "finished"
    assert summaries > 0, "the model's trigger was not used"
    assert any(is_summary_request(request.messages) for request in model.requests)


def test_a_model_that_names_no_trigger_is_summarized_at_the_engines_own() -> None:
    _, summaries, _ = summaries_made_with(model_trigger=None, engine_trigger=1)
    _, none_made, _ = summaries_made_with(model_trigger=None, engine_trigger=10_000_000)

    assert summaries > 0
    assert none_made == 0


def test_a_refused_summarizer_call_stops_the_conversation_without_a_second_try() -> None:
    model = summarizing_model()
    recorder = Recorder(refuse=lambda conversation, source: source is CallSource.SUMMARIZATION)
    engine = LangChainAgentEngine(summary_trigger_tokens=1, summary_kept_messages=2)
    conversation = engine.open(
        AgentSpec("main", chat(model), INSTRUCTIONS, [echo_tool()]), recorder
    )

    with pytest.raises(BudgetReachedError):
        conversation.send("Echo four words.")

    assert not any(is_summary_request(request.messages) for request in model.requests)
    assert recorder.count("starting", CallSource.SUMMARIZATION) == 1
    assert recorder.count("finished", CallSource.SUMMARIZATION) == 0
    assert recorder.retries == []


def test_a_second_send_after_summarizing_sends_the_summary_and_the_kept_messages() -> None:
    calls: list[int] = []

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        if is_summary_request(messages):
            return text("SUMMARY of the echoes")
        if messages[-1].text == "Second.":
            return text("second done")
        calls.append(len(calls))
        done = len(calls) - 1
        return text("first done") if done >= 3 else tool_call("echo", {"word": "w"}, f"c{done}")

    model = ScriptedChatModel(respond=respond, answer=unused)
    engine = LangChainAgentEngine(summary_trigger_tokens=1, summary_kept_messages=2)
    conversation = engine.open(
        AgentSpec("main", chat(model), INSTRUCTIONS, [echo_tool()]), Recorder()
    )

    first = conversation.send("First.")
    before = len(model.requests)
    second = conversation.send("Second.")

    assert (first, second) == ("first done", "second done")
    summary_request, agent_request = (request.messages for request in model.requests[before:])
    assert is_summary_request(summary_request)
    assert "echo w" in summary_request[0].text
    assert [(type(message), message.text) for message in agent_request[1:2]] == [
        (HumanMessage, "First.")
    ]
    assert "SUMMARY of the echoes" in agent_request[2].text
    assert [(type(message), message.text) for message in agent_request[3:]] == [
        (AIMessage, "first done"),
        (HumanMessage, "Second."),
    ]
    assert isinstance(agent_request[0], SystemMessage)
    assert tool_results(agent_request) == []


def test_a_send_that_fails_leaves_the_conversation_as_it_was() -> None:
    failing = {"on": False}

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        if failing["on"] and messages[-1].text == "Broken.":
            raise RuntimeError("model unavailable")
        return text(f"reply to {messages[-1].text}")

    model = ScriptedChatModel(respond=respond, answer=unused)
    conversation = LangChainAgentEngine().open(
        AgentSpec("main", chat(model), INSTRUCTIONS, []), Recorder()
    )
    conversation.send("First.")
    failing["on"] = True

    with pytest.raises(RuntimeError, match="model unavailable"):
        conversation.send("Broken.")
    failing["on"] = False
    conversation.send("Third.")

    assert [message.text for message in model.requests[-1].messages[1:]] == [
        "First.",
        "reply to First.",
        "Third.",
    ]


def test_a_long_conversation_keeps_about_as_much_memory_as_its_history() -> None:
    turns = 30
    reply_characters = 10_000

    def padded_echo(word: str) -> str:
        return word + "x" * reply_characters

    tool = StructuredTool.from_function(func=padded_echo, name="echo", description="Echo.")

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        done = len(tool_results(messages))
        return text("done") if done == turns else tool_call("echo", {"word": str(done)}, f"c{done}")

    model = ScriptedChatModel(respond=respond, answer=unused)
    conversation = LangChainAgentEngine().open(
        AgentSpec("main", chat(model), INSTRUCTIONS, [tool]), Recorder()
    )

    kept, reply = kept_by(lambda: conversation.send("Echo thirty words."))

    history = sum(len(message.text) for message in model.requests[-1].messages)
    assert reply == "done"
    assert history > turns * reply_characters
    assert kept < 8 * history, f"kept {kept:,} bytes for a history of {history:,} characters"


def test_a_tool_reply_is_reported_when_its_tool_ends_and_the_model_gets_the_same_message() -> None:
    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        if tool_results(messages):
            return text("done")
        return tool_call("echo", {"word": "one"})

    model = ScriptedChatModel(respond=respond, answer=unused)
    recorder = Recorder()
    spec = AgentSpec("main", chat(model), INSTRUCTIONS, [echo_tool()])

    LangChainAgentEngine().open(spec, recorder).send("Start.")

    assert [each.event for each in recorder.heard] == [
        "starting",
        "finished",
        "replied",
        "starting",
        "finished",
    ]
    [reported] = recorder.heard[2].messages
    sent = [m for m in recorder.heard[3].messages if isinstance(m, ToolMessage)]
    assert reported.id is not None
    assert [(m.id, m.text) for m in sent] == [(reported.id, "echo one")]
    assert [type(m) for m in model.requests[-1].messages] == [
        SystemMessage,
        HumanMessage,
        AIMessage,
        ToolMessage,
    ]


TASK = "TASK-7f3a: audit the target and write every file."
CORRECTION = "CORRECTION-9c1e: also cover units u3 and u4."
SUMMARY = "SUMMARY-b2d4 of the reading"
TOO_LONG = "too long to summarize"
LARGE = 12_000


def reader() -> BaseTool:
    def read(size: int) -> str:
        return "x" * size

    return StructuredTool.from_function(func=read, name="read", description="Read a file.")


def read_call(size: int, call_id: str) -> AIMessage:
    return tool_call("read", {"size": size}, call_id)


def reading_model(
    plan: list[int],
    summarize: Callable[[], AIMessage] = lambda: text(SUMMARY),
    call: Callable[[int, str], AIMessage] = read_call,
) -> ScriptedChatModel:
    """An agent that reads one file of the next size in `plan` per call, then answers."""

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        if is_summary_request(messages):
            return summarize()
        if not plan:
            return text("done")
        return call(plan.pop(0), f"c{len(model.requests)}")

    model = ScriptedChatModel(respond=respond, answer=unused)
    return model


def reading_conversation(model: ScriptedChatModel, kept: int) -> AgentConversation:
    engine = LangChainAgentEngine(summary_trigger_tokens=20_000, summary_kept_messages=kept)
    return engine.open(AgentSpec("main", chat(model), INSTRUCTIONS, [reader()]), Recorder())


def agent_requests(model: ScriptedChatModel) -> list[list[BaseMessage]]:
    return [each.messages for each in model.requests if not is_summary_request(each.messages)]


def request_after_first_summary(model: ScriptedChatModel) -> list[BaseMessage]:
    summarized = [n for n, each in enumerate(model.requests) if is_summary_request(each.messages)]
    assert summarized, "no summarizer call was made"
    return model.requests[summarized[0] + 1].messages


def holding(messages: Sequence[BaseMessage], needle: str) -> list[int]:
    return [n for n, message in enumerate(messages) if needle in message.text]


def test_a_summary_of_a_long_history_is_written_by_the_summarizer_and_not_by_a_fallback() -> None:
    model = reading_model([LARGE] * 12)

    reply = reading_conversation(model, kept=4).send(TASK)

    after = request_after_first_summary(model)
    summarizer_request = next(
        each.messages for each in model.requests if is_summary_request(each.messages)
    )
    assert reply == "done"
    assert holding(after, SUMMARY)
    assert TASK in summarizer_request[0].text
    assert not any(holding(request, TOO_LONG) for request in agent_requests(model))


def test_the_task_stays_word_for_word_and_once_before_the_summary() -> None:
    model = reading_model([LARGE] * 12)

    reading_conversation(model, kept=4).send(TASK)

    after = request_after_first_summary(model)
    [task] = holding(after, TASK)
    [summary] = holding(after, SUMMARY)
    assert isinstance(after[task], HumanMessage)
    assert after[task].text == TASK
    assert task < summary


def test_the_task_is_still_there_once_after_two_summaries() -> None:
    model = reading_model([LARGE] * 24)

    reading_conversation(model, kept=4).send(TASK)

    summaries = [each for each in model.requests if is_summary_request(each.messages)]
    last = agent_requests(model)[-1]
    assert len(summaries) >= 2
    assert len(holding(last, TASK)) == 1
    assert len(holding(last, SUMMARY)) == 1
    assert not any(holding(request, TOO_LONG) for request in agent_requests(model))


def test_a_correction_before_the_kept_messages_stays_between_the_summary_and_them() -> None:
    plan = [LARGE] * 2
    model = reading_model(plan)
    conversation = reading_conversation(model, kept=4)
    conversation.send(TASK)
    plan.extend([LARGE] * 12)

    conversation.send(CORRECTION)

    after = request_after_first_summary(model)
    [task] = holding(after, TASK)
    [summary] = holding(after, SUMMARY)
    [correction] = holding(after, CORRECTION)
    assert after[correction].text == CORRECTION
    assert isinstance(after[correction], HumanMessage)
    assert task < summary < correction
    assert len(after) - 1 - correction == 4
    assert not any(isinstance(message, HumanMessage) for message in after[correction + 1 :])


def test_a_correction_among_the_kept_messages_appears_once() -> None:
    plan = [100]
    model = reading_model(plan)
    conversation = reading_conversation(model, kept=4)
    conversation.send(TASK)
    plan.append(100_000)

    conversation.send(CORRECTION)

    after = request_after_first_summary(model)
    [task] = holding(after, TASK)
    [summary] = holding(after, SUMMARY)
    [correction] = holding(after, CORRECTION)
    assert task < summary < correction
    assert len(after) - 1 - correction == 2


def test_a_summary_that_could_only_replace_the_task_is_not_made() -> None:
    model = reading_model([100, 100])
    task = f"{TASK} {'y' * 100_000}"

    reply = reading_conversation(model, kept=4).send(task)

    last = agent_requests(model)[-1]
    assert reply == "done"
    assert not [each for each in model.requests if is_summary_request(each.messages)]
    assert [type(message) for message in last] == [
        SystemMessage,
        HumanMessage,
        AIMessage,
        ToolMessage,
        AIMessage,
        ToolMessage,
    ]
    assert last[1].text == task


def too_long() -> AIMessage:
    raise ModelCallError("the API returned status 400: too long") from ContextOverflowError("long")


class RefusedWithCodeError(Exception):
    code = "context_length_exceeded"


def too_long_by_code() -> AIMessage:
    raise ModelCallError("Codex returned status 400: too long") from RefusedWithCodeError("long")


def unavailable() -> AIMessage:
    raise ModelCallError("the API returned status 500: unavailable")


@pytest.mark.parametrize("refusal", [too_long, too_long_by_code])
def test_a_summary_the_model_refuses_as_too_long_drops_the_older_messages_and_keeps_the_task(
    refusal: Callable[[], AIMessage],
) -> None:
    model = reading_model([LARGE] * 8, summarize=refusal)

    reply = reading_conversation(model, kept=4).send(TASK)

    last = agent_requests(model)[-1]
    [task] = holding(last, TASK)
    [line] = holding(last, TOO_LONG)
    assert reply == "done"
    assert last[task].text == TASK
    assert task < line
    assert len(last) < 2 * 8
    assert not any(holding(request, SUMMARY) for request in agent_requests(model))


def reasoning_read_call(size: int, call_id: str) -> AIMessage:
    """An Anthropic-style reply: an even size comes with a thinking block and a tool call, an odd
    size with a redacted thinking block, a text block and a tool call."""
    tool_use = {"type": "tool_use", "id": call_id, "name": "read", "input": {"size": size}}
    blocks: list[str | dict[str, object]] = (
        [{"type": "thinking", "thinking": f"plan {call_id}", "signature": f"sig-{call_id}"}]
        if size % 2 == 0
        else [
            {"type": "redacted_thinking", "data": f"data-{call_id}"},
            {"type": "text", "text": f"reading {size}"},
        ]
    )
    return AIMessage(
        content=[*blocks, tool_use],
        tool_calls=[{"id": call_id, "name": "read", "args": {"size": size}}],
    )


def block_types(message: BaseMessage) -> list[str]:
    if isinstance(message.content, str):
        return []
    return [block if isinstance(block, str) else str(block["type"]) for block in message.content]


def dict_blocks(message: BaseMessage) -> list[dict[str, Any]]:
    return [block for block in message.content if isinstance(block, dict)]


def assistant_block_types(messages: Sequence[BaseMessage]) -> list[list[str]]:
    return [block_types(message) for message in messages if isinstance(message, AIMessage)]


def sent_without_thinking(messages: Sequence[BaseMessage]) -> None:
    kept = [message for message in messages if isinstance(message, AIMessage)]
    assert {"thinking", "redacted_thinking"}.isdisjoint(
        block for message in messages for block in block_types(message)
    ), "a thinking block was sent after the history was replaced"
    assert sorted(assistant_block_types(messages)) == [["text", "tool_use"], ["tool_use"]]
    for message in kept:
        [call] = message.tool_calls
        [tool_use] = [block for block in dict_blocks(message) if "input" in block]
        assert (call["name"], tool_use["id"], tool_use["input"]) == (
            "read",
            call["id"],
            call["args"],
        )
    [text_block] = [block for message in kept for block in dict_blocks(message) if "text" in block]
    assert text_block["text"] == f"reading {LARGE + 1}"


def test_after_a_summary_the_kept_messages_are_sent_without_thinking_blocks() -> None:
    model = reading_model([LARGE, LARGE + 1] * 6, call=reasoning_read_call)

    reading_conversation(model, kept=4).send(TASK)

    after = request_after_first_summary(model)
    assert holding(after, SUMMARY)
    sent_without_thinking(after)


def test_after_the_line_for_a_summary_that_was_too_long_the_kept_messages_lose_thinking() -> None:
    model = reading_model([LARGE, LARGE + 1] * 4, summarize=too_long, call=reasoning_read_call)

    reading_conversation(model, kept=4).send(TASK)

    after = next(request for request in agent_requests(model) if holding(request, TOO_LONG))
    sent_without_thinking(after)


def test_without_a_summary_the_thinking_blocks_are_sent_back_to_the_model() -> None:
    model = reading_model([100, 101, 100, 101], call=reasoning_read_call)

    reading_conversation(model, kept=4).send(TASK)

    last = agent_requests(model)[-1]
    assert not [each for each in model.requests if is_summary_request(each.messages)]
    assert assistant_block_types(last) == [
        ["thinking", "tool_use"],
        ["redacted_thinking", "text", "tool_use"],
        ["thinking", "tool_use"],
        ["redacted_thinking", "text", "tool_use"],
    ]


def test_a_summary_call_that_fails_for_another_reason_still_fails_the_conversation() -> None:
    model = reading_model([LARGE] * 8, summarize=unavailable)

    with pytest.raises(ModelCallError, match="status 500"):
        reading_conversation(model, kept=4).send(TASK)


def test_a_summary_longer_than_what_it_replaces_is_not_used() -> None:
    model = reading_model([100, 100, 100_000], summarize=lambda: text(SUMMARY + "z" * 60_000))

    reply = reading_conversation(model, kept=4).send(TASK)

    last = agent_requests(model)[-1]
    assert reply == "done"
    assert [each for each in model.requests if is_summary_request(each.messages)]
    assert not holding(last, SUMMARY)
    assert [type(message) for message in last] == [
        SystemMessage,
        HumanMessage,
        AIMessage,
        ToolMessage,
        AIMessage,
        ToolMessage,
        AIMessage,
        ToolMessage,
    ]


class ProviderError(Exception):
    """What an SDK error looks like to muninn: a status, a provider code, a message."""

    def __init__(
        self, status_code: int, code: str | None = None, headers: dict[str, str] | None = None
    ) -> None:
        super().__init__(f"provider status {status_code}")
        self.status_code = status_code
        self.code = code
        self.response = httpx.Response(status_code, headers=headers)


def api_error(
    status: int, code: str | None = None, headers: dict[str, str] | None = None
) -> ModelCallError:
    error = ModelCallError(f"the API returned status {status}: provider text")
    error.__cause__ = ProviderError(status, code, headers)
    return error


def caused_by(cause: Exception) -> ModelCallError:
    error = ModelCallError(f"API call failed: {cause}")
    error.__cause__ = cause
    return error


def resets_in(seconds: float, cause: Exception | None = None) -> UsageLimitError:
    error = UsageLimitError("usage limit reached", datetime.now(UTC) + timedelta(seconds=seconds))
    error.__cause__ = cause
    return error


def failing_then_answering(*errors: Exception) -> ScriptedChatModel:
    pending = list(errors)

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        if pending:
            raise pending.pop(0)
        return text("done")

    return ScriptedChatModel(respond=respond, answer=unused)


def retrying_engine(
    sleeps: list[float],
    summary_trigger_tokens: int = SUMMARY_TRIGGER_TOKENS,
    summary_kept_messages: int = SUMMARY_KEPT_MESSAGES,
) -> LangChainAgentEngine:
    return LangChainAgentEngine(summary_trigger_tokens, summary_kept_messages, sleep=sleeps.append)


def open_main(
    model: ScriptedChatModel, recorder: Recorder, sleeps: list[float]
) -> AgentConversation:
    return retrying_engine(sleeps).open(AgentSpec("main", chat(model), INSTRUCTIONS, []), recorder)


def test_a_call_that_fails_once_with_a_503_is_tried_again_and_the_conversation_goes_on() -> None:
    model = failing_then_answering(api_error(503))
    recorder = Recorder()
    sleeps: list[float] = []

    reply = open_main(model, recorder, sleeps).send("Start.")

    [retry] = recorder.retries
    assert reply == "done"
    assert sleeps == [5.0]
    assert (retry.conversation, retry.source, retry.attempt, retry.attempts, retry.wait) == (
        "main",
        CallSource.AGENT,
        1,
        5,
        5.0,
    )
    assert "503" in str(retry.error)
    assert recorder.count("starting") == 2
    assert recorder.count("finished") == 1
    assert len(model.requests) == 1


@pytest.mark.parametrize(
    "failure",
    [
        api_error(408),
        api_error(409),
        api_error(429, "rate_limit_exceeded"),
        api_error(500),
        api_error(503),
        api_error(529),
        caused_by(httpx.ConnectError("connection refused")),
        caused_by(httpx.ReadTimeout("timed out")),
    ],
    ids=lambda failure: str(failure.__cause__),
)
def test_a_failure_that_looks_transient_is_tried_again(failure: ModelCallError) -> None:
    recorder = Recorder()
    sleeps: list[float] = []

    reply = open_main(failing_then_answering(failure), recorder, sleeps).send("Start.")

    assert reply == "done"
    assert sleeps == [5.0]
    assert len(recorder.retries) == 1


@pytest.mark.parametrize(
    "failure",
    [
        api_error(400),
        api_error(401),
        api_error(404),
        api_error(422),
        api_error(429, "insufficient_quota"),
        caused_by(ContextOverflowError("long")),
        caused_by(RuntimeError("a bug")),
        ModelCallError("API call failed: no provider error behind it"),
        RuntimeError("a bug of muninn"),
        UsageLimitError("usage limit reached with no reset time"),
        resets_in(2 * 3600),
    ],
    ids=lambda failure: f"{type(failure).__name__}-{failure.__cause__}-{failure}",
)
def test_a_failure_that_cannot_pass_by_waiting_ends_the_call_at_once(failure: Exception) -> None:
    model = failing_then_answering(failure, failure)
    recorder = Recorder()
    sleeps: list[float] = []

    with pytest.raises(type(failure)):
        open_main(model, recorder, sleeps).send("Start.")

    assert sleeps == []
    assert recorder.retries == []
    assert recorder.count("starting") == 1


def test_a_usage_limit_of_the_provider_that_resets_soon_is_waited_out_until_the_reset() -> None:
    model = failing_then_answering(resets_in(30, ProviderError(429)))
    sleeps: list[float] = []

    reply = open_main(model, Recorder(), sleeps).send("Start.")

    assert reply == "done"
    assert sleeps == [pytest.approx(30, abs=3)]


def test_the_error_still_ends_the_call_after_the_last_try() -> None:
    model = failing_then_answering(*[api_error(503) for _ in range(6)])
    recorder = Recorder()
    sleeps: list[float] = []

    with pytest.raises(ModelCallError, match="status 503"):
        open_main(model, recorder, sleeps).send("Start.")

    assert sleeps == [5.0, 10.0, 20.0, 40.0, 60.0]
    assert tuple(sleeps) == RETRY_WAITS
    assert [(retry.attempt, retry.attempts) for retry in recorder.retries] == [
        (n, 5) for n in range(1, 6)
    ]
    assert recorder.count("starting") == 6
    assert recorder.count("finished") == 0


def test_a_call_that_fails_five_times_and_then_answers_succeeds() -> None:
    model = failing_then_answering(*[api_error(500) for _ in range(5)])
    sleeps: list[float] = []

    assert open_main(model, Recorder(), sleeps).send("Start.") == "done"
    assert len(sleeps) == 5


def test_the_budget_is_checked_before_each_try() -> None:
    model = failing_then_answering(api_error(503), api_error(503))
    starts: list[int] = []

    def refuse_the_second(conversation: str, source: CallSource) -> bool:
        starts.append(1)
        return len(starts) == 2

    recorder = Recorder(refuse=refuse_the_second)
    sleeps: list[float] = []

    with pytest.raises(BudgetReachedError):
        open_main(model, recorder, sleeps).send("Start.")

    assert recorder.count("starting") == 2
    assert sleeps == [5.0]
    assert len(recorder.retries) == 1
    assert model.requests == []


def test_a_summarizer_call_that_fails_once_with_a_503_is_tried_again() -> None:
    summaries = []

    def summarize() -> AIMessage:
        summaries.append(1)
        if len(summaries) == 1:
            raise api_error(503)
        return text(SUMMARY)

    model = reading_model([LARGE] * 8, summarize=summarize)
    recorder = Recorder()
    sleeps: list[float] = []
    engine = retrying_engine(sleeps, summary_trigger_tokens=20_000, summary_kept_messages=4)

    reply = engine.open(AgentSpec("main", chat(model), INSTRUCTIONS, [reader()]), recorder).send(
        TASK
    )

    answered = [each for each in model.requests if is_summary_request(each.messages)]
    [retry] = recorder.retries
    assert reply == "done"
    assert answered
    assert (retry.conversation, retry.source, retry.attempt) == (
        "main",
        CallSource.SUMMARIZATION,
        1,
    )
    assert sleeps == [5.0]
    assert recorder.count("starting", CallSource.SUMMARIZATION) == len(answered) + 1
    assert any(holding(request, SUMMARY) for request in agent_requests(model))


def test_a_summarizer_call_that_fails_with_a_400_is_not_tried_again() -> None:
    def refuse() -> AIMessage:
        raise api_error(400)

    model = reading_model([LARGE] * 8, summarize=refuse)
    recorder = Recorder()
    sleeps: list[float] = []
    engine = retrying_engine(sleeps, summary_trigger_tokens=20_000, summary_kept_messages=4)
    conversation = engine.open(AgentSpec("main", chat(model), INSTRUCTIONS, [reader()]), recorder)

    with pytest.raises(ModelCallError, match="status 400"):
        conversation.send(TASK)

    assert recorder.count("starting", CallSource.SUMMARIZATION) == 1
    assert sleeps == []


def anthropic_model(server: FakeApi, model: str = "claude-fake") -> ChatModel:
    provider = ApiProvider(
        "anthropic",
        home=Path("unused-home"),
        environ={"ANTHROPIC_API_KEY": "k"},
        base_url=server.url,
    )
    return provider.chat_model(ModelSpec.parse(f"anthropic:{model}"))


def anthropic_tool_round(name: str, args: dict[str, Any]) -> Reply:
    body = json.loads(anthropic_reply(args).body)
    body["content"][0]["name"] = name
    return Reply(200, json.dumps(body).encode(), "application/json")


def test_both_requests_ask_for_the_cache_and_the_second_starts_with_the_messages_of_the_first() -> (
    None
):
    with fake_api() as server:
        server.replies += [
            anthropic_tool_round("echo", {"word": "w"}),
            anthropic_text_reply("done"),
        ]
        conversation = LangChainAgentEngine(retry_waits=()).open(
            AgentSpec("main", anthropic_model(server), INSTRUCTIONS, [echo_tool()]), Recorder()
        )

        reply = conversation.send("Start.")

        first, second = (seen.payload for seen in server.requests)
    assert reply == "done"
    assert first["cache_control"] == second["cache_control"] == {"type": "ephemeral"}
    assert len(second["messages"]) > len(first["messages"])
    assert second["messages"][: len(first["messages"])] == first["messages"]
    assert second["system"] == first["system"]
    assert second["tools"] == first["tools"]


def test_a_503_of_the_real_api_adapter_is_tried_again() -> None:
    recorder = Recorder()
    sleeps: list[float] = []
    with fake_api() as server:
        server.replies += [failure_reply(503, "overloaded"), anthropic_text_reply("done")]
        conversation = retrying_engine(sleeps).open(
            AgentSpec("main", anthropic_model(server), INSTRUCTIONS, []), recorder
        )

        reply = conversation.send("Start.")

        assert len(server.requests) == 2
    assert reply == "done"
    assert sleeps == [5.0]
    assert len(recorder.retries) == 1


def test_a_429_that_says_the_quota_is_used_up_is_not_tried_again_through_the_real_adapter() -> None:
    recorder = Recorder()
    sleeps: list[float] = []
    with fake_api() as server:
        provider_model = ApiProvider(
            "openai",
            home=Path("unused-home"),
            environ={"OPENAI_API_KEY": "k"},
            base_url=f"{server.url}/v1",
        ).chat_model(ModelSpec.parse("openai:gpt-fake"))
        server.replies += [
            failure_reply(429, "You exceeded your current quota", code="insufficient_quota")
        ]
        conversation = retrying_engine(sleeps).open(
            AgentSpec("main", provider_model, INSTRUCTIONS, []), recorder
        )

        with pytest.raises(ModelCallError, match="429"):
            conversation.send("Start.")

        assert len(server.requests) == 1
    assert sleeps == []
    assert recorder.retries == []


def test_a_429_with_a_short_retry_after_is_waited_out_through_the_real_adapter() -> None:
    recorder = Recorder()
    sleeps: list[float] = []
    with fake_api() as server:
        server.replies += [
            failure_reply(429, "slow down", {"retry-after": "8"}),
            anthropic_text_reply("done"),
        ]
        conversation = retrying_engine(sleeps).open(
            AgentSpec("main", anthropic_model(server), INSTRUCTIONS, []), recorder
        )

        assert conversation.send("Start.") == "done"
    assert sleeps == [pytest.approx(8, abs=2)]


def test_a_429_with_a_long_retry_after_ends_the_call_through_the_real_adapter() -> None:
    recorder = Recorder()
    sleeps: list[float] = []
    with fake_api() as server:
        server.replies += [failure_reply(429, "slow down", {"retry-after": "3600"})]
        conversation = retrying_engine(sleeps).open(
            AgentSpec("main", anthropic_model(server), INSTRUCTIONS, []), recorder
        )

        with pytest.raises(UsageLimitError):
            conversation.send("Start.")

        assert len(server.requests) == 1
    assert sleeps == []


def http_date_in(seconds: float) -> str:
    return format_datetime(datetime.now(UTC) + timedelta(seconds=seconds), usegmt=True)


@pytest.mark.parametrize(
    ("failure", "waited"),
    [
        (api_error(503, headers={"retry-after": "56"}), 56.0),
        (api_error(503, headers={"retry-after-ms": "30000"}), 30.0),
        (api_error(503, headers={"retry-after": "2"}), 5.0),
        (api_error(429, headers={"retry-after-ms": "20000", "retry-after": "50"}), 20.0),
    ],
    ids=["seconds", "milliseconds", "shorter-than-the-backoff", "ms-first"],
)
def test_the_wait_before_a_retry_is_at_least_the_delay_the_provider_asked_for(
    failure: ModelCallError, waited: object
) -> None:
    sleeps: list[float] = []

    reply = open_main(failing_then_answering(failure), Recorder(), sleeps).send("Start.")

    assert reply == "done"
    assert sleeps == [waited]


def test_the_wait_before_a_retry_is_at_least_the_http_date_the_provider_asked_for() -> None:
    sleeps: list[float] = []
    failure = api_error(429, headers={"retry-after": http_date_in(30)})

    reply = open_main(failing_then_answering(failure), Recorder(), sleeps).send("Start.")

    assert reply == "done"
    assert sleeps == [pytest.approx(30, abs=2)]


@pytest.mark.parametrize(
    "failure",
    [
        api_error(503, headers={"retry-after": "3600"}),
        api_error(503, headers={"retry-after": "61"}),
        api_error(503, headers={"retry-after-ms": "61000"}),
        api_error(429, headers={"retry-after": http_date_in(3600)}),
    ],
    ids=["an-hour", "just-over-the-longest-wait", "milliseconds", "http-date"],
)
def test_a_provider_delay_longer_than_the_longest_wait_ends_the_call_at_once(
    failure: ModelCallError,
) -> None:
    recorder = Recorder()
    sleeps: list[float] = []

    with pytest.raises(ModelCallError):
        open_main(failing_then_answering(failure, failure), recorder, sleeps).send("Start.")

    assert sleeps == []
    assert recorder.retries == []
    assert recorder.count("starting") == 1


def test_a_503_with_a_retry_after_of_the_real_adapter_is_waited_out() -> None:
    recorder = Recorder()
    sleeps: list[float] = []
    with fake_api() as server:
        server.replies += [
            failure_reply(503, "overloaded", {"retry-after": "56"}),
            anthropic_text_reply("done"),
        ]
        conversation = retrying_engine(sleeps).open(
            AgentSpec("main", anthropic_model(server), INSTRUCTIONS, []), recorder
        )

        assert conversation.send("Start.") == "done"
    assert sleeps == [56.0]


def test_a_429_with_an_http_date_of_the_real_adapter_is_waited_out() -> None:
    recorder = Recorder()
    sleeps: list[float] = []
    with fake_api() as server:
        server.replies += [
            failure_reply(429, "slow down", {"retry-after": http_date_in(30)}),
            anthropic_text_reply("done"),
        ]
        conversation = retrying_engine(sleeps).open(
            AgentSpec("main", anthropic_model(server), INSTRUCTIONS, []), recorder
        )

        assert conversation.send("Start.") == "done"
    assert sleeps == [pytest.approx(30, abs=3)]


def test_a_usage_limit_that_muninn_raised_itself_is_not_tried_again() -> None:
    model = failing_then_answering(resets_in(30), resets_in(30))
    recorder = Recorder()
    sleeps: list[float] = []

    with pytest.raises(UsageLimitError):
        open_main(model, recorder, sleeps).send("Start.")

    assert sleeps == []
    assert recorder.retries == []
    assert recorder.count("starting") == 1


def test_a_429_that_says_the_quota_is_used_up_is_not_waited_out_for_its_short_retry_after() -> None:
    quota = resets_in(8, ProviderError(429, "insufficient_quota"))
    recorder = Recorder()
    sleeps: list[float] = []

    with pytest.raises(UsageLimitError):
        open_main(failing_then_answering(quota, quota), recorder, sleeps).send("Start.")

    assert sleeps == []
    assert recorder.retries == []
    assert recorder.count("starting") == 1


def test_a_quota_used_up_with_a_short_retry_after_is_not_tried_again_through_the_real_adapter() -> (
    None
):
    recorder = Recorder()
    sleeps: list[float] = []
    with fake_api() as server:
        model = ApiProvider(
            "openai",
            home=Path("unused-home"),
            environ={"OPENAI_API_KEY": "k"},
            base_url=f"{server.url}/v1",
        ).chat_model(ModelSpec.parse("openai:gpt-fake"))
        server.replies += [
            failure_reply(
                429, "You exceeded your current quota", {"retry-after": "8"}, "insufficient_quota"
            ),
            openai_text_reply("done"),
        ]
        conversation = retrying_engine(sleeps).open(
            AgentSpec("main", model, INSTRUCTIONS, []), recorder
        )

        with pytest.raises(UsageLimitError):
            conversation.send("Start.")

        assert len(server.requests) == 1
    assert sleeps == []


def openai_chat(server: FakeApi) -> ChatModel:
    return ApiProvider(
        "openai",
        home=Path("unused-home"),
        environ={"OPENAI_API_KEY": "k"},
        base_url=f"{server.url}/v1",
    ).chat_model(ModelSpec.parse("openai:gpt-fake"))


def test_a_failed_response_with_a_server_error_in_a_200_reply_is_tried_again() -> None:
    recorder = Recorder()
    sleeps: list[float] = []
    with fake_api() as server:
        server.replies += [openai_failed_reply("server_error"), openai_text_reply("done")]
        conversation = retrying_engine(sleeps).open(
            AgentSpec("main", openai_chat(server), INSTRUCTIONS, []), recorder
        )

        assert conversation.send("Start.") == "done"

        assert len(server.requests) == 2
    assert sleeps == [5.0]
    assert len(recorder.retries) == 1


@pytest.mark.parametrize("code", ["invalid_prompt", "bio_policy", "invalid_image"])
def test_a_failed_response_that_waiting_cannot_fix_ends_the_call_at_once(code: str) -> None:
    recorder = Recorder()
    sleeps: list[float] = []
    with fake_api() as server:
        server.replies += [openai_failed_reply(code), openai_text_reply("done")]
        conversation = retrying_engine(sleeps).open(
            AgentSpec("main", openai_chat(server), INSTRUCTIONS, []), recorder
        )

        with pytest.raises(ModelCallError) as raised:
            conversation.send("Start.")

        assert len(server.requests) == 1
    assert getattr(raised.value.__cause__, "code", None) == code
    assert sleeps == []


def budgeted(
    model: ScriptedChatModel, sleeps: list[float]
) -> tuple[Transcript, Allowance, AgentConversation]:
    transcript = Transcript(
        SimpleNamespace(append_message=lambda *args: None),
        "run",
        "node",
        Price(Rates(1.0, 1.0, 1.0)),
    )
    allowance = Allowance(5.0)
    transcript.allowance = allowance
    conversation = retrying_engine(sleeps).open(
        AgentSpec("main", chat(model), INSTRUCTIONS, []), _Meter(transcript)
    )
    return transcript, allowance, conversation


def test_a_failure_of_the_last_try_that_may_have_been_billed_makes_the_cost_unknown() -> None:
    model = failing_then_answering(
        *[api_error(503) for _ in range(5)], caused_by(httpx.ReadTimeout("timed out"))
    )
    sleeps: list[float] = []
    transcript, allowance, conversation = budgeted(model, sleeps)

    with pytest.raises(ModelCallError, match="timed out"):
        conversation.send("Start.")

    assert len(sleeps) == 5
    assert transcript.model_retries == 5
    assert not allowance.cost_known


def test_a_failure_that_ends_the_call_at_once_and_may_have_been_billed_makes_the_cost_unknown() -> (
    None
):
    failure = caused_by(httpx.DecodingError("garbled reply"))
    transcript, allowance, conversation = budgeted(failing_then_answering(failure), [])

    with pytest.raises(ModelCallError, match="garbled reply"):
        conversation.send("Start.")

    assert transcript.model_retries == 0
    assert not allowance.cost_known


@pytest.mark.parametrize(
    "failure",
    [
        api_error(400),
        api_error(503),
        caused_by(httpx.ConnectError("connection refused")),
        caused_by(ContextOverflowError("long")),
        resets_in(2 * 3600, ProviderError(429)),
    ],
    ids=lambda failure: f"{type(failure).__name__}-{failure.__cause__}",
)
def test_a_failure_that_did_not_cost_anything_keeps_the_cost_known(
    failure: Exception,
) -> None:
    _, allowance, conversation = budgeted(failing_then_answering(*[failure for _ in range(6)]), [])

    with pytest.raises(type(failure)):
        conversation.send("Start.")

    assert allowance.cost_known


def test_a_504_may_have_been_billed_so_the_budget_stops_the_next_try() -> None:
    transcript, allowance, conversation = budgeted(failing_then_answering(api_error(504)), [])

    with pytest.raises(BudgetReachedError, match="unknown"):
        conversation.send("Start.")

    assert transcript.model_retries == 1
    assert not allowance.cost_known


def test_a_429_whose_two_delays_disagree_waits_for_the_longer_one() -> None:
    headers = {"retry-after": "8", "retry-after-ms": "120000"}
    quota = resets_in(8, ProviderError(429, headers=headers))
    recorder = Recorder()
    sleeps: list[float] = []

    with pytest.raises(UsageLimitError):
        open_main(failing_then_answering(quota, quota), recorder, sleeps).send("Start.")

    assert sleeps == []
    assert recorder.count("starting") == 1


def test_a_429_whose_longer_delay_is_in_milliseconds_waits_that_long_if_it_can() -> None:
    headers = {"retry-after": "8", "retry-after-ms": "20000"}
    sleeps: list[float] = []

    reply = open_main(
        failing_then_answering(resets_in(8, ProviderError(429, headers=headers))),
        Recorder(),
        sleeps,
    ).send("Start.")

    assert reply == "done"
    assert sleeps == [pytest.approx(20.0)]


def test_a_429_with_two_disagreeing_delays_ends_the_call_through_the_real_adapter() -> None:
    sleeps: list[float] = []
    with fake_api() as server:
        server.replies += [
            failure_reply(429, "slow down", {"retry-after": "8", "retry-after-ms": "120000"}),
            anthropic_text_reply("done"),
        ]
        conversation = retrying_engine(sleeps).open(
            AgentSpec("main", anthropic_model(server), INSTRUCTIONS, []), Recorder()
        )

        with pytest.raises(UsageLimitError):
            conversation.send("Start.")

        assert len(server.requests) == 1
    assert sleeps == []


@pytest.mark.parametrize(
    "failure",
    [
        api_error(503, headers={"x-should-retry": "false"}),
        api_error(500, headers={"X-Should-Retry": "False"}),
        api_error(408, headers={"x-should-retry": "false"}),
        resets_in(8, ProviderError(429, headers={"x-should-retry": "false"})),
    ],
    ids=["503", "mixed-case", "408", "usage-limit"],
)
def test_a_response_that_says_not_to_retry_ends_the_call_at_once(failure: Exception) -> None:
    recorder = Recorder()
    sleeps: list[float] = []

    with pytest.raises(type(failure)):
        open_main(failing_then_answering(failure, failure), recorder, sleeps).send("Start.")

    assert sleeps == []
    assert recorder.retries == []
    assert recorder.count("starting") == 1


def test_a_response_that_says_to_retry_is_tried_again() -> None:
    failure = api_error(503, headers={"x-should-retry": "true"})
    sleeps: list[float] = []

    assert open_main(failing_then_answering(failure), Recorder(), sleeps).send("Start.") == "done"
    assert sleeps == [5.0]


def test_a_503_that_says_not_to_retry_ends_the_call_through_the_real_adapter() -> None:
    sleeps: list[float] = []
    with fake_api() as server:
        server.replies += [
            failure_reply(503, "overloaded", {"x-should-retry": "false"}),
            anthropic_text_reply("done"),
        ]
        conversation = retrying_engine(sleeps).open(
            AgentSpec("main", anthropic_model(server), INSTRUCTIONS, []), Recorder()
        )

        with pytest.raises(ModelCallError, match="503"):
            conversation.send("Start.")

        assert len(server.requests) == 1
    assert sleeps == []


class CodedError(Exception):
    """An error of a provider SDK that has a provider code and no HTTP status."""

    def __init__(self, code: str) -> None:
        super().__init__(f"coded {code}")
        self.code = code


@pytest.mark.parametrize("code", ["server_error", "rate_limit_exceeded"])
def test_an_error_with_a_transient_provider_code_and_no_status_is_tried_again(code: str) -> None:
    sleeps: list[float] = []

    reply = open_main(failing_then_answering(caused_by(CodedError(code))), Recorder(), sleeps).send(
        "Start."
    )

    assert reply == "done"
    assert sleeps == [5.0]


def test_an_error_with_another_provider_code_and_no_status_ends_the_call_at_once() -> None:
    sleeps: list[float] = []

    with pytest.raises(ModelCallError):
        open_main(
            failing_then_answering(caused_by(CodedError("invalid_prompt"))), Recorder(), sleeps
        ).send("Start.")

    assert sleeps == []


@pytest.mark.parametrize(
    "cause",
    [
        ResponseFailedError("server_error", "failed"),
        ResponseFailedError("invalid_prompt", "refused"),
        CodedError("server_error"),
    ],
    ids=lambda cause: f"{type(cause).__name__}-{cause.code}",
)
def test_a_failure_the_provider_reported_itself_keeps_the_cost_known(cause: Exception) -> None:
    failure = caused_by(cause)
    _, allowance, conversation = budgeted(failing_then_answering(*[failure for _ in range(6)]), [])

    with pytest.raises(ModelCallError):
        conversation.send("Start.")

    assert allowance.cost_known
