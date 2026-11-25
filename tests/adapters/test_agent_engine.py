import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import pytest
from langchain_core.exceptions import ContextOverflowError
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool

from fakes import ScriptedChatModel, text, tool_call
from muninn.adapters.agent_engine import LangChainAgentEngine
from muninn.core.errors import BudgetReachedError, ModelCallError
from muninn.core.models import Billing
from muninn.flow.ports import AgentConversation, AgentSpec, CallSource, ChatModel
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
class Recorder:
    """A ModelCalls that keeps what it heard and can refuse a call."""

    refuse: Callable[[str, CallSource], bool] = lambda conversation, source: False
    heard: list[Heard] = field(default_factory=list)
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


def test_a_refused_summarizer_call_is_retried_without_a_request_and_then_stops() -> None:
    model = summarizing_model()
    recorder = Recorder(refuse=lambda conversation, source: source is CallSource.SUMMARIZATION)
    engine = LangChainAgentEngine(summary_trigger_tokens=1, summary_kept_messages=2)
    conversation = engine.open(
        AgentSpec("main", chat(model), INSTRUCTIONS, [echo_tool()]), recorder
    )

    with pytest.raises(BudgetReachedError):
        conversation.send("Echo four words.")

    assert not any(is_summary_request(request.messages) for request in model.requests)
    assert recorder.count("starting", CallSource.SUMMARIZATION) == 3
    assert recorder.count("finished", CallSource.SUMMARIZATION) == 0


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


def reading_model(
    plan: list[int], summarize: Callable[[], AIMessage] = lambda: text(SUMMARY)
) -> ScriptedChatModel:
    """An agent that reads one file of the next size in `plan` per call, then answers."""

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        if is_summary_request(messages):
            return summarize()
        if not plan:
            return text("done")
        return tool_call("read", {"size": plan.pop(0)}, f"c{len(model.requests)}")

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
