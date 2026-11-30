from collections.abc import Callable, Iterator
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from test_api import WAYS_OF_ASKING

from fake_api import (
    ABSENT,
    DECLINED_DETAILS,
    FakeApi,
    anthropic_declined_reply,
    fake_api,
)
from fake_codex import Reply
from muninn.adapters.model_retry import wait_at_least
from muninn.core.errors import ModelCallError
from muninn.flow.failed_calls import ModelDeclinedError, may_have_been_billed

EXPLANATION = DECLINED_DETAILS["explanation"]


@pytest.fixture
def server() -> Iterator[FakeApi]:
    with fake_api() as fake:
        yield fake


def declined_by(way: Callable[[str, FakeApi], Any], server: FakeApi, reply: Reply) -> Any:
    server.replies.append(reply)
    with pytest.raises(ModelDeclinedError) as caught:
        way("anthropic", server)
    assert len(server.requests) == 1
    return caught.value


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_a_declined_reply_raises_with_the_category_and_the_explanation_the_api_gave(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    error = declined_by(way, server, anthropic_declined_reply())

    assert issubclass(type(error), ModelCallError)
    assert error.category == "cyber"
    assert error.explanation == EXPLANATION
    assert str(error) == f"the model declined the request (category cyber): {EXPLANATION}"


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_the_reply_a_declined_call_carries_has_the_token_counts_of_the_reply(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    error = declined_by(way, server, anthropic_declined_reply())

    assert isinstance(error.reply, AIMessage)
    assert error.reply.usage_metadata is not None
    assert error.reply.usage_metadata["input_tokens"] == 12
    assert error.reply.usage_metadata["output_tokens"] == 3


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_a_declined_reply_that_gives_no_token_counts_carries_no_usage_data(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    error = declined_by(way, server, anthropic_declined_reply(usage=ABSENT))

    assert error.reply.usage_metadata is None


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
@pytest.mark.parametrize("details", [None, ABSENT], ids=["null", "absent"])
def test_a_declined_reply_without_stop_details_has_no_category_and_no_explanation(
    details: Any, way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    error = declined_by(way, server, anthropic_declined_reply(details))

    assert (error.category, error.explanation) == (None, None)
    assert str(error) == "the model declined the request"


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_a_declined_reply_with_a_category_and_no_explanation_ends_its_message_after_the_category(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    error = declined_by(
        way, server, anthropic_declined_reply({"type": "refusal", "category": "cyber"})
    )

    assert error.explanation is None
    assert str(error) == "the model declined the request (category cyber)"


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_a_declined_reply_with_an_explanation_and_a_null_category_names_only_the_explanation(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    details = {"type": "refusal", "category": None, "explanation": "No."}

    error = declined_by(way, server, anthropic_declined_reply(details))

    assert error.category is None
    assert str(error) == "the model declined the request: No."


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_a_declined_reply_with_partial_content_still_raises_and_keeps_that_content(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    partial = [{"type": "text", "text": "The first half of an"}]

    error = declined_by(way, server, anthropic_declined_reply(content=partial))

    assert error.reply.text == "The first half of an"


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_a_declined_call_is_not_tried_again_and_its_cost_is_known(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    error = declined_by(way, server, anthropic_declined_reply())

    assert wait_at_least(error, 60.0) is None
    assert may_have_been_billed(error) is False
