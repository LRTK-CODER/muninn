import asyncio
import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from pydantic import BaseModel

from fake_api import (
    ABSENT,
    ANTHROPIC_PATH,
    OPENAI_PATH,
    REQUEST_ID,
    FakeApi,
    anthropic_reply,
    anthropic_text_reply,
    anthropic_text_reply_with_usage,
    failure_reply,
    fake_api,
    invalid_request_reply,
    openai_failed_reply,
    openai_reply,
    openai_text_reply,
)
from fake_codex import Reply, with_headers
from folder_cases import list_files_tool, list_with_unencodable_name, strings_in
from muninn.adapters.api import ApiProvider
from muninn.adapters.api_keys import api_keys_path, save_api_key
from muninn.adapters.model_retry import wait_at_least
from muninn.core.errors import ModelCallError, ModelUnavailableError, UsageLimitError
from muninn.core.flow import ModelSpec
from muninn.core.models import Billing
from muninn.flow.agent import STRUCTURED_OUTPUT
from muninn.flow.failed_calls import may_have_been_billed

KEY = "not-a-real-key"
VARIABLES = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
PATHS = {"anthropic": ANTHROPIC_PATH, "openai": OPENAI_PATH}
REPLIES: dict[str, Callable[..., Reply]] = {"anthropic": anthropic_reply, "openai": openai_reply}


FORCED_ANSWER = (
    {"type": "tool", "name": "Answer"},
    {"type": "function", "function": {"name": "Answer"}},
)


class Answer(BaseModel):
    """The final answer."""

    files: list[str]


@pytest.fixture
def server() -> Iterator[FakeApi]:
    with fake_api() as fake:
        yield fake


def provider_for(name: str, server: FakeApi | None = None, **environ: str) -> ApiProvider:
    base_url = None
    if server is not None:
        base_url = f"{server.url}/v1" if name == "openai" else server.url
    return ApiProvider(
        name, home=Path("unused-home"), environ={VARIABLES[name]: KEY, **environ}, base_url=base_url
    )


def ask(name: str, server: FakeApi) -> Any:
    chat = provider_for(name, server).chat_model(ModelSpec.parse(f"{name}:claude-fake"))
    return chat.model.invoke([HumanMessage("hi")])


@pytest.mark.parametrize("name", ["anthropic", "openai"])
def test_the_model_reports_api_billing_and_no_subscription_usage(name: str) -> None:
    chat = provider_for(name).chat_model(ModelSpec.parse(f"{name}:some-model"))

    assert chat.billing is Billing.API
    assert chat.usage() is None


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"])
def test_an_anthropic_model_with_a_million_token_window_names_a_summary_trigger_of_400000(
    model: str,
) -> None:
    chat = provider_for("anthropic").chat_model(ModelSpec.parse(f"anthropic:{model}"))

    assert chat.summary_trigger_tokens == 400_000


@pytest.mark.parametrize(
    "spec", ["anthropic:claude-haiku-4-5", "anthropic:some-model", "openai:claude-sonnet-5-5"]
)
def test_a_model_not_known_to_have_a_million_token_window_names_no_summary_trigger(
    spec: str,
) -> None:
    parsed = ModelSpec.parse(spec)
    chat = provider_for(parsed.provider).chat_model(parsed)

    assert chat.summary_trigger_tokens is None


@pytest.mark.parametrize("name", ["anthropic", "openai"])
def test_a_missing_key_names_both_ways_to_give_one_before_any_request(
    name: str, tmp_path: Path
) -> None:
    provider = ApiProvider(name, home=tmp_path, environ={})

    with pytest.raises(ModelUnavailableError) as caught:
        provider.chat_model(ModelSpec.parse(f"{name}:some-model"))

    assert VARIABLES[name] in str(caught.value)
    assert f"muninn auth login {name}" in str(caught.value)


def test_only_the_variable_of_the_asked_provider_is_needed() -> None:
    provider = provider_for("openai", ANTHROPIC_API_KEY="")

    provider.chat_model(ModelSpec.parse("openai:some-model"))


def test_the_key_is_read_from_the_saved_file_when_the_variable_is_not_set(tmp_path: Path) -> None:
    save_api_key(tmp_path, "openai", KEY)
    provider = ApiProvider("openai", home=tmp_path, environ={})

    chat = provider.chat_model(ModelSpec.parse("openai:some-model"))

    assert chat.model.openai_api_key.get_secret_value() == KEY  # type: ignore[attr-defined]


def test_an_environment_variable_wins_over_the_saved_file(tmp_path: Path) -> None:
    save_api_key(tmp_path, "openai", "from-the-file")
    provider = ApiProvider("openai", home=tmp_path, environ={"OPENAI_API_KEY": KEY})

    chat = provider.chat_model(ModelSpec.parse("openai:some-model"))

    assert chat.model.openai_api_key.get_secret_value() == KEY  # type: ignore[attr-defined]


def test_an_empty_variable_falls_back_to_the_saved_file(tmp_path: Path) -> None:
    save_api_key(tmp_path, "anthropic", KEY)
    provider = ApiProvider("anthropic", home=tmp_path, environ={"ANTHROPIC_API_KEY": ""})

    chat = provider.chat_model(ModelSpec.parse("anthropic:some-model"))

    assert chat.model.anthropic_api_key.get_secret_value() == KEY  # type: ignore[attr-defined]


def test_a_dotenv_file_in_the_working_directory_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text(f"OPENAI_API_KEY={KEY}\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    provider = ApiProvider("openai", home=tmp_path / "home", environ={})

    with pytest.raises(ModelUnavailableError, match="OPENAI_API_KEY"):
        provider.chat_model(ModelSpec.parse("openai:some-model"))


def test_a_malformed_key_file_stops_the_run_naming_the_file_and_not_its_content(
    tmp_path: Path,
) -> None:
    path = api_keys_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text('{"openai": 7, "note": "SECRET-IN-FILE"}')
    provider = ApiProvider("openai", home=tmp_path, environ={})

    with pytest.raises(ModelUnavailableError) as caught:
        provider.chat_model(ModelSpec.parse("openai:some-model"))

    assert str(path) in str(caught.value)
    assert "SECRET-IN-FILE" not in str(caught.value)


@pytest.mark.parametrize("name", ["anthropic", "openai"])
def test_the_key_never_shows_up_in_the_model_text(name: str) -> None:
    chat = provider_for(name).chat_model(ModelSpec.parse(f"{name}:some-model"))

    assert KEY not in repr(chat)
    assert KEY not in str(chat.model)


def test_anthropic_sends_the_key_and_reports_tokens_with_the_cached_ones_inside(
    server: FakeApi,
) -> None:
    server.replies.append(anthropic_reply({"files": ["a.py"]}))

    reply = ask("anthropic", server)

    assert server.requests[0].path == ANTHROPIC_PATH
    assert server.requests[0].headers["authorization"] == f"Bearer {KEY}"
    assert isinstance(reply, AIMessage)
    assert reply.usage_metadata is not None
    assert reply.usage_metadata["input_tokens"] == 100
    assert reply.usage_metadata["output_tokens"] == 5
    assert reply.usage_metadata["input_token_details"]["cache_read"] == 90


def test_openai_sends_the_key_and_reports_tokens_with_the_cached_ones_inside(
    server: FakeApi,
) -> None:
    server.replies.append(openai_reply({"files": ["a.py"]}))

    reply = ask("openai", server)

    assert server.requests[0].path == OPENAI_PATH
    assert server.requests[0].headers["authorization"] == f"Bearer {KEY}"
    assert isinstance(reply, AIMessage)
    assert reply.usage_metadata is not None
    assert reply.usage_metadata["input_tokens"] == 100
    assert reply.usage_metadata["input_token_details"]["cache_read"] == 90


@pytest.mark.parametrize("name", ["anthropic", "openai"])
def test_the_agents_structured_output_call_works_and_forces_the_answer_tool(
    name: str, server: FakeApi
) -> None:
    server.replies.append(REPLIES[name]({"files": ["a.py"]}))
    chat = provider_for(name, server).chat_model(ModelSpec.parse(f"{name}:claude-fake"))

    answer: Any = chat.model.with_structured_output(
        Answer, method="function_calling", strict=True, include_raw=True
    ).invoke([HumanMessage("hi")])

    assert answer["parsed"] == Answer(files=["a.py"])
    assert answer["raw"].usage_metadata["input_token_details"]["cache_read"] == 90
    payload = server.requests[0].payload
    assert payload["tool_choice"] in (
        {"type": "tool", "name": "Answer"},
        {"type": "function", "name": "Answer"},
    )


@pytest.mark.parametrize(
    ("name", "reply", "constrained"),
    [
        ("anthropic", lambda: anthropic_text_reply('{"files": ["a.py"]}'), "output_config"),
        ("openai", lambda: openai_reply({"files": ["a.py"]}), "tools"),
    ],
)
def test_the_final_answer_is_constrained_to_the_schema_by_the_providers_own_mechanism(
    name: str, reply: Callable[[], Reply], constrained: str, server: FakeApi
) -> None:
    server.replies.append(reply())
    chat = provider_for(name, server).chat_model(ModelSpec.parse(f"{name}:model-fake"))

    answer: Any = chat.model.with_structured_output(
        Answer, include_raw=True, **STRUCTURED_OUTPUT[chat.structured_output]
    ).invoke([HumanMessage("hi")])

    assert answer["parsed"] == Answer(files=["a.py"])
    payload = server.requests[0].payload
    if constrained == "output_config":
        assert payload["output_config"]["format"]["type"] == "json_schema"
        assert "tools" not in payload
    else:
        assert payload["tools"][0]["strict"] is True


def test_openai_asks_for_strict_tool_arguments(server: FakeApi) -> None:
    server.replies.append(openai_reply({"files": []}))
    chat = provider_for("openai", server).chat_model(ModelSpec.parse("openai:gpt-fake"))

    chat.model.with_structured_output(
        Answer, method="function_calling", strict=True, include_raw=True
    ).invoke([HumanMessage("hi")])

    assert server.requests[0].payload["tools"][0]["strict"] is True


@pytest.mark.parametrize("name", ["anthropic", "openai"])
def test_a_rejected_key_is_reported_without_the_provider_text_or_the_key(
    name: str, server: FakeApi
) -> None:
    server.replies.append(failure_reply(401, f"Incorrect API key provided: {KEY[:4]}***"))

    with pytest.raises(ModelCallError) as caught:
        ask(name, server)

    message = str(caught.value)
    assert VARIABLES[name] in message
    assert KEY[:4] not in message
    assert len(server.requests) == 1


@pytest.mark.parametrize("name", ["anthropic", "openai"])
def test_a_rate_limit_with_a_reset_stops_the_run_as_a_usage_limit(
    name: str, server: FakeApi
) -> None:
    server.replies.append(failure_reply(429, "slow down", {"retry-after": "120"}))
    before = datetime.now(UTC)

    with pytest.raises(UsageLimitError) as caught:
        ask(name, server)

    assert caught.value.resets_at is not None
    assert (
        before + timedelta(seconds=110) < caught.value.resets_at < before + timedelta(seconds=180)
    )
    assert len(server.requests) == 1


@pytest.mark.parametrize("name", ["anthropic", "openai"])
def test_a_rate_limit_without_a_reset_is_a_model_call_error(name: str, server: FakeApi) -> None:
    server.replies.append(failure_reply(429, "slow down"))

    with pytest.raises(ModelCallError, match="429"):
        ask(name, server)

    assert len(server.requests) == 1


@pytest.mark.parametrize("name", ["anthropic", "openai"])
def test_a_server_error_is_a_model_call_error_and_is_not_retried(
    name: str, server: FakeApi
) -> None:
    server.replies.append(failure_reply(500, "boom"))

    with pytest.raises(ModelCallError, match=r"500.*boom"):
        ask(name, server)

    assert len(server.requests) == 1


def test_a_failed_response_in_a_200_reply_is_a_model_call_error_with_the_providers_code(
    server: FakeApi,
) -> None:
    server.replies.append(openai_failed_reply("server_error", "The server had an error"))

    with pytest.raises(ModelCallError, match="The server had an error") as caught:
        ask("openai", server)

    assert getattr(caught.value.__cause__, "code", None) == "server_error"
    assert len(server.requests) == 1


@pytest.mark.parametrize("name", ["anthropic", "openai"])
def test_a_tool_reply_that_names_a_file_that_is_not_utf8_reaches_the_model_escaped(
    name: str, server: FakeApi, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "source").mkdir()
    list_with_unencodable_name(monkeypatch, tmp_path / "source")
    listing = list_files_tool(tmp_path / "source").invoke({})
    server.replies.append(
        anthropic_text_reply("done") if name == "anthropic" else openai_reply({"files": []})
    )
    asked = AIMessage(
        "", tool_calls=[{"name": "list_files", "args": {}, "id": "call_1", "type": "tool_call"}]
    )
    chat = provider_for(name, server).chat_model(ModelSpec.parse(f"{name}:claude-fake"))

    chat.model.invoke([HumanMessage("look"), asked, ToolMessage(listing, tool_call_id="call_1")])

    [seen] = server.requests
    texts = list(strings_in(seen.payload))
    assert any("notes\\udcff.txt" in text for text in texts)
    assert not any("\udcff" in text for text in texts)


CUT_OFF = Reply(200, b'{"id": "resp_1", "object": "response", "outp', "application/json")
WRONG_SHAPE = Reply(200, b"{}", "application/json")


def ask_asynchronously(name: str, server: FakeApi) -> Any:
    chat = provider_for(name, server).chat_model(ModelSpec.parse(f"{name}:claude-fake"))
    return asyncio.run(chat.model.ainvoke([HumanMessage("hi")]))


WAYS_OF_ASKING = [ask, ask_asynchronously]


@pytest.mark.parametrize("name", ["anthropic", "openai"])
@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_a_200_reply_cut_off_in_the_middle_is_a_model_call_error_that_may_have_been_billed(
    name: str, way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    server.replies.append(CUT_OFF)

    with pytest.raises(ModelCallError, match="reply could not be read") as caught:
        way(name, server)

    assert may_have_been_billed(caught.value), "the provider answered, so the call may be billed"
    assert len(server.requests) == 1


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_a_200_reply_of_the_wrong_shape_from_openai_is_a_model_call_error_that_may_have_been_billed(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    server.replies.append(WRONG_SHAPE)

    with pytest.raises(ModelCallError, match="reply could not be read") as caught:
        way("openai", server)

    assert may_have_been_billed(caught.value), "the provider answered, so the call may be billed"


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_a_response_the_api_answered_as_failed_keeps_the_providers_code_and_costs_nothing(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    server.replies.append(openai_failed_reply("server_error", "The server had an error"))

    with pytest.raises(ModelCallError, match="The server had an error") as caught:
        way("openai", server)

    assert getattr(caught.value.__cause__, "code", None) == "server_error"
    assert not may_have_been_billed(caught.value), "a failed response carries the provider's code"


UNREADABLE_BODIES = {
    "{}": Reply(200, b"{}", "application/json"),
    "[]": Reply(200, b"[]", "application/json"),
    "null": Reply(200, b"null", "application/json"),
    "a string": Reply(200, b'"text"', "application/json"),
    "a number": Reply(200, b"42", "application/json"),
    "an HTML page": Reply(200, b"<html><body>gateway</body></html>", "text/html"),
    "bytes that are not UTF-8": Reply(200, b"\xff\xfe\xfa", "application/json"),
}


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
@pytest.mark.parametrize("body", UNREADABLE_BODIES.values(), ids=UNREADABLE_BODIES.keys())
def test_a_200_reply_from_anthropic_that_cannot_be_read_may_have_been_billed(
    body: Reply, way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    server.replies.append(body)

    with pytest.raises(ModelCallError, match="reply could not be read") as caught:
        way("anthropic", server)

    assert may_have_been_billed(caught.value), "the provider answered, so the call may be billed"
    assert len(server.requests) == 1


NO_TOKEN_COUNTS = {
    "no usage key": ABSENT,
    "usage is null": None,
    "usage is empty": {},
    "only output_tokens": {"output_tokens": 5},
    "only input_tokens": {"input_tokens": 10},
}


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
@pytest.mark.parametrize("usage", NO_TOKEN_COUNTS.values(), ids=NO_TOKEN_COUNTS.keys())
def test_an_anthropic_reply_that_gives_no_token_counts_has_no_usage_data(
    usage: Any, way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    server.replies.append(anthropic_text_reply_with_usage("hello", usage))

    reply = way("anthropic", server)

    assert reply.text == "hello"
    assert reply.usage_metadata is None


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_an_anthropic_reply_that_reports_zero_tokens_keeps_a_usage_of_zero_tokens(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    server.replies.append(
        anthropic_text_reply_with_usage("hello", {"input_tokens": 0, "output_tokens": 0})
    )

    reply = way("anthropic", server)

    assert reply.usage_metadata is not None
    assert reply.usage_metadata["input_tokens"] == 0
    assert reply.usage_metadata["output_tokens"] == 0


def invoke_with_bad_argument(chat: Any) -> Any:
    return chat.invoke([HumanMessage("hi")], tool_choice=object())


def ainvoke_with_bad_argument(chat: Any) -> Any:
    return asyncio.run(chat.ainvoke([HumanMessage("hi")], tool_choice=object()))


WAYS_OF_ASKING_WITH_A_BAD_ARGUMENT = [invoke_with_bad_argument, ainvoke_with_bad_argument]


@pytest.mark.parametrize("name", ["anthropic", "openai"])
@pytest.mark.parametrize("way", WAYS_OF_ASKING_WITH_A_BAD_ARGUMENT, ids=["sync", "async"])
def test_an_error_with_no_reply_behind_it_passes_the_adapter_unchanged(
    name: str, way: Callable[[Any], Any], server: FakeApi
) -> None:
    chat = provider_for(name, server).chat_model(ModelSpec.parse(f"{name}:claude-fake"))

    with pytest.raises(TypeError, match="not JSON serializable"):
        way(chat.model)

    assert server.requests == [], "the request was never sent"


@pytest.mark.parametrize("name", ["anthropic", "openai"])
@pytest.mark.parametrize("way", WAYS_OF_ASKING_WITH_A_BAD_ARGUMENT, ids=["sync", "async"])
def test_a_call_that_was_answered_does_not_make_the_next_call_with_a_bad_argument_a_reply_error(
    name: str, way: Callable[[Any], Any], server: FakeApi
) -> None:
    server.replies.append(
        anthropic_text_reply("done") if name == "anthropic" else openai_text_reply("done")
    )
    chat = provider_for(name, server).chat_model(ModelSpec.parse(f"{name}:claude-fake"))
    chat.model.invoke([HumanMessage("hi")])

    with pytest.raises(TypeError, match="not JSON serializable"):
        way(chat.model)

    assert len(server.requests) == 1, "only the first call reached the server"


def test_two_calls_at_once_on_one_model_are_told_apart(server: FakeApi) -> None:
    server.replies.append(UNREADABLE_BODIES["{}"])
    chat = provider_for("anthropic", server).chat_model(ModelSpec.parse("anthropic:claude-fake"))

    async def both() -> tuple[Any, Any]:
        answered = chat.model.ainvoke([HumanMessage("hi")])
        never_sent = chat.model.ainvoke([HumanMessage("hi")], tool_choice=object())
        return await asyncio.gather(answered, never_sent, return_exceptions=True)

    answered, never_sent = asyncio.run(both())

    assert isinstance(answered, ModelCallError), f"the answered call raised {answered!r}"
    assert may_have_been_billed(answered), "the provider answered the first call"
    assert isinstance(never_sent, TypeError), f"the call never sent raised {never_sent!r}"
    assert len(server.requests) == 1


ACCOUNT_LIMIT_WORDS = "You have reached your specified API usage limits."
ACCOUNT_LIMIT = f"{ACCOUNT_LIMIT_WORDS} You will regain access on 2026-12-01 at 00:00 UTC."
ACCOUNT_RESETS_AT = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)


def asked_and_refused(
    way: Callable[[str, FakeApi], Any], reply: Reply, server: FakeApi, name: str = "anthropic"
) -> UsageLimitError | ModelCallError:
    server.replies.append(reply)
    with pytest.raises((UsageLimitError, ModelCallError)) as caught:
        way(name, server)
    assert len(server.requests) == 1
    error = caught.value
    assert isinstance(error, UsageLimitError | ModelCallError)
    return error


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_the_usage_limit_of_an_anthropic_account_is_a_usage_limit_with_the_time_of_the_reply(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    error = asked_and_refused(way, invalid_request_reply(ACCOUNT_LIMIT), server)

    assert isinstance(error, UsageLimitError), f"raised {type(error).__name__}: {error}"
    assert error.resets_at == ACCOUNT_RESETS_AT
    assert str(error) == (
        "the Anthropic account reached its usage limit; access comes back at "
        f"{ACCOUNT_RESETS_AT.astimezone():%Y-%m-%d %H:%M %Z} (request {REQUEST_ID})"
    )
    assert getattr(error.__cause__, "status_code", None) == 400
    assert ACCOUNT_LIMIT_WORDS in str(getattr(error.__cause__, "message", ""))


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
@pytest.mark.parametrize(
    "text",
    [
        ACCOUNT_LIMIT_WORDS,
        f"{ACCOUNT_LIMIT_WORDS} You will regain access tomorrow.",
        f"{ACCOUNT_LIMIT_WORDS} You will regain access on 2026-13-45 at 99:99 UTC.",
    ],
    ids=["no time", "no date", "a time that does not exist"],
)
def test_the_usage_limit_of_an_anthropic_account_with_no_readable_time_has_no_reset(
    text: str, way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    error = asked_and_refused(way, invalid_request_reply(text), server)

    assert isinstance(error, UsageLimitError), f"raised {type(error).__name__}: {error}"
    assert error.resets_at is None
    assert str(error) == f"the Anthropic account reached its usage limit (request {REQUEST_ID})"
    assert getattr(error.__cause__, "status_code", None) == 400


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
@pytest.mark.parametrize(
    ("text", "message"),
    [
        (
            ACCOUNT_LIMIT,
            "the Anthropic account reached its usage limit; access comes back at "
            f"{ACCOUNT_RESETS_AT.astimezone():%Y-%m-%d %H:%M %Z}",
        ),
        (ACCOUNT_LIMIT_WORDS, "the Anthropic account reached its usage limit"),
    ],
    ids=["with a time", "no time"],
)
def test_the_usage_limit_of_an_anthropic_account_from_a_reply_with_no_request_id_names_none(
    text: str, message: str, way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    error = asked_and_refused(way, invalid_request_reply(text, request_id=None), server)

    assert isinstance(error, UsageLimitError), f"raised {type(error).__name__}: {error}"
    assert str(error) == message


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_the_usage_limit_of_an_anthropic_account_is_known_by_its_words_at_another_status(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    error = asked_and_refused(way, invalid_request_reply(ACCOUNT_LIMIT, status=403), server)

    assert isinstance(error, UsageLimitError), f"raised {type(error).__name__}: {error}"
    assert error.resets_at == ACCOUNT_RESETS_AT
    assert getattr(error.__cause__, "status_code", None) == 403


@pytest.mark.parametrize("name", ["anthropic", "openai"])
@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_another_bad_request_is_a_model_call_error_that_names_status_400(
    name: str, way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    server.replies.append(invalid_request_reply("messages: text content blocks must be non-empty"))

    with pytest.raises(ModelCallError, match=r"status 400.*non-empty") as caught:
        way(name, server)

    assert not isinstance(caught.value, UsageLimitError)
    assert len(server.requests) == 1


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_the_usage_limit_of_an_anthropic_account_at_status_429_keeps_the_time_of_the_reply(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    reply = with_headers(invalid_request_reply(ACCOUNT_LIMIT, status=429), {"retry-after": "120"})
    error = asked_and_refused(way, reply, server)

    assert isinstance(error, UsageLimitError), f"raised {type(error).__name__}: {error}"
    assert error.resets_at == ACCOUNT_RESETS_AT, f"resets_at was {error.resets_at}"
    assert "access comes back at" in str(error)


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_the_words_of_the_account_limit_in_an_openai_reply_are_an_ordinary_failed_call(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    error = asked_and_refused(way, invalid_request_reply(ACCOUNT_LIMIT), server, "openai")

    assert not isinstance(error, UsageLimitError), f"raised {type(error).__name__}: {error}"
    assert str(error).startswith("the API returned status 400: "), f"message was: {error}"


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_the_words_of_the_account_limit_outside_the_message_of_an_anthropic_error_are_ordinary(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    body = {
        "type": "error",
        "error": {"type": "invalid_request_error", "message": "messages: bad"},
        "request_id": REQUEST_ID,
        "note": ACCOUNT_LIMIT,
    }
    error = asked_and_refused(
        way, Reply(400, json.dumps(body).encode(), "application/json"), server
    )

    assert not isinstance(error, UsageLimitError), f"raised {type(error).__name__}: {error}"
    assert str(error).startswith("the API returned status 400: "), f"message was: {error}"


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_the_usage_limit_of_an_anthropic_account_names_the_request_id_of_the_header(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    reply = with_headers(
        invalid_request_reply(ACCOUNT_LIMIT, request_id=None), {"request-id": "req_fromheader"}
    )
    error = asked_and_refused(way, reply, server)

    assert isinstance(error, UsageLimitError), f"raised {type(error).__name__}: {error}"
    assert str(error).endswith("(request req_fromheader)"), f"message was: {error}"


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_the_usage_limit_of_an_anthropic_account_is_not_waited_for_and_costs_nothing(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    in_two_days = (datetime.now(UTC) + timedelta(days=2)).strftime("%Y-%m-%d at %H:%M UTC")
    text = f"{ACCOUNT_LIMIT_WORDS} You will regain access on {in_two_days}."
    error = asked_and_refused(way, invalid_request_reply(text), server)

    assert isinstance(error, UsageLimitError), f"raised {type(error).__name__}: {error}"
    assert error.resets_at is not None
    assert wait_at_least(error, 3600.0) is None
    assert not may_have_been_billed(error)


def plain(model: Any) -> Any:
    return model


@tool
def echo(word: str) -> str:
    """Echo the word."""
    return word


def with_a_tool(model: Any) -> Any:
    return model.bind_tools([echo])


def with_a_structured_answer(model: Any) -> Any:
    return model.with_structured_output(Answer, include_raw=True, method="json_schema")


KINDS_OF_CALL = {
    "plain": plain,
    "with a tool bound": with_a_tool,
    "asking for a structured answer": with_a_structured_answer,
}
CACHE_MARKER = {"type": "ephemeral"}


def blocks_with_a_marker(value: Any) -> list[Any]:
    if isinstance(value, dict):
        return [value] * ("cache_control" in value) + [
            found for each in value.values() for found in blocks_with_a_marker(each)
        ]
    if isinstance(value, list):
        return [found for each in value for found in blocks_with_a_marker(each)]
    return []


@pytest.mark.parametrize("way", ["sync", "async"])
@pytest.mark.parametrize("kind", KINDS_OF_CALL.values(), ids=KINDS_OF_CALL.keys())
def test_every_anthropic_request_asks_for_the_prompt_cache_at_the_top_of_the_body_only(
    kind: Callable[[Any], Any], way: str, server: FakeApi
) -> None:
    server.replies.append(anthropic_text_reply('{"files": ["a.py"]}'))
    model = kind(
        provider_for("anthropic", server).chat_model(ModelSpec.parse("anthropic:claude-fake")).model
    )
    messages = [SystemMessage("Be brief."), HumanMessage("hi")]

    if way == "sync":
        model.invoke(messages)
    else:
        asyncio.run(model.ainvoke(messages))

    payload = server.requests[0].payload
    assert payload["cache_control"] == CACHE_MARKER
    below_the_top = {key: value for key, value in payload.items() if key != "cache_control"}
    assert blocks_with_a_marker(below_the_top) == [], (
        "no message, system block or tool has a marker"
    )


@pytest.mark.parametrize("way", ["sync", "async"])
@pytest.mark.parametrize("kind", KINDS_OF_CALL.values(), ids=KINDS_OF_CALL.keys())
def test_every_anthropic_request_asks_for_the_medium_effort(
    kind: Callable[[Any], Any], way: str, server: FakeApi
) -> None:
    server.replies.append(anthropic_text_reply('{"files": ["a.py"]}'))
    model = kind(
        provider_for("anthropic", server).chat_model(ModelSpec.parse("anthropic:claude-fake")).model
    )
    messages = [SystemMessage("Be brief."), HumanMessage("hi")]

    if way == "sync":
        model.invoke(messages)
    else:
        asyncio.run(model.ainvoke(messages))

    assert server.requests[0].payload["output_config"]["effort"] == "medium"


@pytest.mark.parametrize("way", ["sync", "async"])
def test_the_effort_of_an_anthropic_request_does_not_replace_the_format_of_a_structured_answer(
    way: str, server: FakeApi
) -> None:
    server.replies.append(anthropic_text_reply('{"files": ["a.py"]}'))
    model = with_a_structured_answer(
        provider_for("anthropic", server).chat_model(ModelSpec.parse("anthropic:claude-fake")).model
    )

    if way == "sync":
        model.invoke([HumanMessage("hi")])
    else:
        asyncio.run(model.ainvoke([HumanMessage("hi")]))

    output_config = server.requests[0].payload["output_config"]
    assert output_config["format"]["type"] == "json_schema"
    assert output_config["effort"] == "medium"


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_a_request_to_openai_carries_no_effort_field(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    server.replies.append(openai_reply({"files": ["a.py"]}))

    way("openai", server)

    assert "output_config" not in server.requests[0].payload


@pytest.mark.parametrize("way", WAYS_OF_ASKING, ids=["sync", "async"])
def test_a_request_to_openai_carries_no_cache_marker(
    way: Callable[[str, FakeApi], Any], server: FakeApi
) -> None:
    server.replies.append(openai_reply({"files": ["a.py"]}))

    way("openai", server)

    assert blocks_with_a_marker(server.requests[0].payload) == []
