from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from langchain_core.tools import BaseTool
from test_agent_engine import Recorder, echo_tool

from fake_api import (
    FakeApi,
    anthropic_declined_reply,
    anthropic_reply,
    anthropic_text_reply,
    fake_api,
)
from fake_codex import Reply
from muninn.adapters.agent_engine import LangChainAgentEngine
from muninn.adapters.api import ApiProvider
from muninn.core.flow import ModelSpec
from muninn.flow.failed_calls import ModelDeclinedError
from muninn.flow.ports import AgentConversation, AgentSpec, CallSource


@pytest.fixture
def server() -> Iterator[FakeApi]:
    with fake_api() as fake:
        yield fake


def open_conversation(
    server: FakeApi,
    recorder: Recorder,
    sleeps: list[float],
    tools: list[BaseTool],
    summary_trigger_tokens: int | None = None,
    **options: int,
) -> AgentConversation:
    api = ApiProvider(
        "anthropic",
        home=Path("unused-home"),
        environ={"ANTHROPIC_API_KEY": "not-a-real-key"},
        base_url=server.url,
    )
    chat = api.chat_model(ModelSpec.parse("anthropic:model-fake"))
    if summary_trigger_tokens is not None:
        chat = replace(chat, summary_trigger_tokens=summary_trigger_tokens)
    engine = LangChainAgentEngine(retry_waits=(5.0, 10.0), sleep=sleeps.append, **options)
    return engine.open(AgentSpec("main", chat, "You are the agent.", tools), recorder)


def echoes(count: int) -> list[Reply]:
    return [
        anthropic_reply({"word": "w"}, tool="echo", call_id=f"toolu_{number}")
        for number in range(count)
    ]


def test_a_declined_call_of_the_agent_stops_the_conversation_and_is_told_once() -> None:
    recorder = Recorder()
    sleeps: list[float] = []
    with fake_api() as server:
        server.replies.append(anthropic_declined_reply())
        conversation = open_conversation(server, recorder, sleeps, [])

        with pytest.raises(ModelDeclinedError) as caught:
            conversation.send("Start.")

        assert len(server.requests) == 1, "the declined call was not sent again"
    assert sleeps == [], "no wait for a retry"
    assert recorder.retries == []
    assert recorder.declinations == [("main", CallSource.AGENT, caught.value)]
    assert caught.value.category == "cyber"
    assert recorder.count("finished") == 0, "the declined reply was not told as a reply"


def test_a_declined_call_after_a_tool_round_is_told_as_the_agents_call() -> None:
    recorder = Recorder()
    with fake_api() as server:
        server.replies += [*echoes(1), anthropic_declined_reply()]
        conversation = open_conversation(server, recorder, [], [echo_tool()])

        with pytest.raises(ModelDeclinedError):
            conversation.send("Echo a word.")

        assert len(server.requests) == 2
    assert [(name, source) for name, source, _ in recorder.declinations] == [
        ("main", CallSource.AGENT)
    ]
    assert recorder.count("finished") == 1, "only the first reply was told as a reply"


def test_a_declined_call_of_the_summarizer_stops_the_conversation_and_is_told_so() -> None:
    recorder = Recorder()
    sleeps: list[float] = []
    with fake_api() as server:
        server.replies += [*echoes(2), anthropic_declined_reply(), anthropic_text_reply("unused")]
        conversation = open_conversation(
            server,
            recorder,
            sleeps,
            [echo_tool()],
            summary_trigger_tokens=1,
            summary_kept_messages=2,
        )

        with pytest.raises(ModelDeclinedError) as caught:
            conversation.send("Echo two words.")

        assert len(server.requests) == 3, "two agent calls and the summarizer's call"
        assert "tools" not in server.requests[2].payload, "the third request is the summarizer's"
    assert sleeps == []
    assert recorder.declinations == [("main", CallSource.SUMMARIZATION, caught.value)]
    assert recorder.count("finished", CallSource.SUMMARIZATION) == 0
    assert recorder.count("finished") == 2
