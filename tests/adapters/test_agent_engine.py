import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool

from fakes import ScriptedChatModel, text, tool_call
from muninn.adapters.agent_engine import LangChainAgentEngine
from muninn.core.errors import BudgetReachedError
from muninn.core.models import Billing
from muninn.flow.ports import AgentSpec, CallSource, ChatModel
from traced_memory import lowest_kept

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
    assert [(type(message), message.text) for message in agent_request[2:]] == [
        (AIMessage, "first done"),
        (HumanMessage, "Second."),
    ]
    assert isinstance(agent_request[0], SystemMessage)
    assert "SUMMARY of the echoes" in agent_request[1].text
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

    def converse() -> tuple[str, int, object]:
        model = ScriptedChatModel(respond=respond, answer=unused)
        conversation = LangChainAgentEngine().open(
            AgentSpec("main", chat(model), INSTRUCTIONS, [tool]), Recorder()
        )
        reply = conversation.send("Echo thirty words.")
        history = sum(len(message.text) for message in model.requests[-1].messages)
        return reply, history, (model, conversation)

    kept, (reply, history, _) = lowest_kept(converse)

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
