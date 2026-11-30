from collections.abc import Callable, Iterator
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from test_api import WAYS_OF_ASKING, ask

from fake_api import (
    FakeApi,
    anthropic_reply,
    anthropic_text_reply,
    fake_api,
    openai_refusal_reply,
)


@pytest.fixture
def server() -> Iterator[FakeApi]:
    with fake_api() as fake:
        yield fake


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_a_reply_that_ended_its_turn_comes_back_as_before(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    server.replies.append(anthropic_text_reply("done"))

    reply = way("anthropic", server)

    assert reply.text == "done"
    assert reply.response_metadata["stop_reason"] == "end_turn"


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_a_reply_that_asks_for_a_tool_comes_back_as_before(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    server.replies.append(anthropic_reply({"files": ["a.py"]}))

    reply = way("anthropic", server)

    assert [call["name"] for call in reply.tool_calls] == ["Answer"]
    assert reply.response_metadata["stop_reason"] == "tool_use"


def test_the_refusal_block_of_an_openai_reply_is_handled_as_before(server: FakeApi) -> None:
    server.replies.append(openai_refusal_reply("I cannot help with that."))

    reply = ask("openai", server)

    assert isinstance(reply, AIMessage)
    assert reply.tool_calls == []
    assert [block.get("refusal") for block in reply.content if isinstance(block, dict)] == [
        "I cannot help with that."
    ]
