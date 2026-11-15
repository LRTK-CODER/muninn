from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel

from fake_api import (
    ANTHROPIC_PATH,
    OPENAI_PATH,
    FakeApi,
    anthropic_reply,
    anthropic_text_reply,
    failure_reply,
    fake_api,
    openai_reply,
)
from fake_codex import Reply
from muninn.adapters.api import ApiProvider, read_dotenv
from muninn.core.errors import ModelCallError, ModelUnavailableError, UsageLimitError
from muninn.core.flow import ModelSpec
from muninn.core.models import Billing
from muninn.flow.agent import STRUCTURED_OUTPUT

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


def provider_for(
    name: str, server: FakeApi | None = None, env_file: Path | None = None, **environ: str
) -> ApiProvider:
    base_url = None
    if server is not None:
        base_url = f"{server.url}/v1" if name == "openai" else server.url
    return ApiProvider(
        name, environ={VARIABLES[name]: KEY, **environ}, env_file=env_file, base_url=base_url
    )


def ask(name: str, server: FakeApi) -> Any:
    chat = provider_for(name, server).chat_model(ModelSpec.parse(f"{name}:claude-fake"))
    return chat.model.invoke([HumanMessage("hi")])


@pytest.mark.parametrize("name", ["anthropic", "openai"])
def test_the_model_reports_api_billing_and_no_subscription_usage(name: str) -> None:
    chat = provider_for(name).chat_model(ModelSpec.parse(f"{name}:some-model"))

    assert chat.billing is Billing.API
    assert chat.usage() is None


@pytest.mark.parametrize("name", ["anthropic", "openai"])
def test_a_missing_key_names_the_variable_before_any_request(name: str, tmp_path: Path) -> None:
    provider = ApiProvider(name, environ={}, env_file=tmp_path / ".env")

    with pytest.raises(ModelUnavailableError, match=VARIABLES[name]):
        provider.chat_model(ModelSpec.parse(f"{name}:some-model"))


def test_only_the_variable_of_the_asked_provider_is_needed() -> None:
    provider = provider_for("openai", ANTHROPIC_API_KEY="")

    provider.chat_model(ModelSpec.parse("openai:some-model"))


def test_the_key_is_read_from_the_env_file_when_the_variable_is_not_set(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(f"OPENAI_API_KEY={KEY}\n", encoding="utf-8")
    provider = ApiProvider("openai", environ={}, env_file=env_file)

    chat = provider.chat_model(ModelSpec.parse("openai:some-model"))

    assert chat.model.openai_api_key.get_secret_value() == KEY  # type: ignore[attr-defined]


def test_an_environment_variable_wins_over_the_env_file(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("OPENAI_API_KEY=from-the-file\n", encoding="utf-8")
    provider = ApiProvider("openai", environ={"OPENAI_API_KEY": KEY}, env_file=env_file)

    chat = provider.chat_model(ModelSpec.parse("openai:some-model"))

    assert chat.model.openai_api_key.get_secret_value() == KEY  # type: ignore[attr-defined]


def test_an_empty_variable_falls_back_to_the_env_file(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(f"ANTHROPIC_API_KEY={KEY}\n", encoding="utf-8")
    provider = ApiProvider("anthropic", environ={"ANTHROPIC_API_KEY": ""}, env_file=env_file)

    chat = provider.chat_model(ModelSpec.parse("anthropic:some-model"))

    assert chat.model.anthropic_api_key.get_secret_value() == KEY  # type: ignore[attr-defined]


def test_an_env_file_with_an_empty_value_counts_as_missing(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("ANTHROPIC_API_KEY=\n", encoding="utf-8")
    provider = ApiProvider("anthropic", environ={}, env_file=env_file)

    with pytest.raises(ModelUnavailableError, match="ANTHROPIC_API_KEY"):
        provider.chat_model(ModelSpec.parse("anthropic:some-model"))


def test_read_dotenv_handles_comments_quotes_and_export(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# a comment\n"
        "\n"
        "PLAIN=one\n"
        "export EXPORTED=two\n"
        'DOUBLE="three # kept"\n'
        "SINGLE='four'\n"
        "TRAILING=five # dropped\n"
        "SPACED = six \n"
        "not a setting\n",
        encoding="utf-8",
    )

    assert read_dotenv(env_file) == {
        "PLAIN": "one",
        "EXPORTED": "two",
        "DOUBLE": "three # kept",
        "SINGLE": "four",
        "TRAILING": "five",
        "SPACED": "six",
    }


def test_read_dotenv_of_a_missing_file_is_empty(tmp_path: Path) -> None:
    assert read_dotenv(tmp_path / ".env") == {}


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
        {
            "type": "function",
            "function": {"name": "Answer"},
        },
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
        assert payload["tools"][0]["function"]["strict"] is True


def test_openai_asks_for_strict_tool_arguments(server: FakeApi) -> None:
    server.replies.append(openai_reply({"files": []}))
    chat = provider_for("openai", server).chat_model(ModelSpec.parse("openai:gpt-fake"))

    chat.model.with_structured_output(
        Answer, method="function_calling", strict=True, include_raw=True
    ).invoke([HumanMessage("hi")])

    assert server.requests[0].payload["tools"][0]["function"]["strict"] is True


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
