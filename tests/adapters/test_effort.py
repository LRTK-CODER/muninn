import asyncio
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import HumanMessage
from langchain_openai.chatgpt_oauth import _ChatGPTToken, _FileChatGPTOAuthTokenProvider
from pydantic import BaseModel

from fake_api import FakeApi, anthropic_text_reply, fake_api, openai_reply
from fake_codex import FakeCodex, fake_codex, id_token, text_reply
from muninn.adapters.api import ApiProvider
from muninn.adapters.codex import CodexProvider, auth_path
from muninn.core.flow import ModelSpec

EFFORTS = ["low", "medium", "high", "xhigh"]


class Answer(BaseModel):
    """The final answer."""

    files: list[str]


def spec_of(provider: str, effort: str | None) -> ModelSpec:
    fields: dict[str, Any] = {"provider": provider, "name": "model-fake"}
    if effort is not None:
        fields["effort"] = effort
    return ModelSpec.model_validate(fields)


def ask_sync(model: Any) -> Any:
    return model.invoke([HumanMessage("hi")])


def ask_async(model: Any) -> Any:
    return asyncio.run(model.ainvoke([HumanMessage("hi")]))


WAYS: dict[str, Callable[[Any], Any]] = {"sync": ask_sync, "async": ask_async}


@pytest.fixture
def codex_server() -> Iterator[FakeCodex]:
    with fake_codex() as fake:
        yield fake


@pytest.fixture
def api_server() -> Iterator[FakeApi]:
    with fake_api() as fake:
        yield fake


def codex_model(muninn_home: Path, server: FakeCodex, effort: str | None) -> Any:
    _FileChatGPTOAuthTokenProvider(path=auth_path(muninn_home)).save(
        _ChatGPTToken(
            access_token="FAKE-ACCESS",
            refresh_token="FAKE-REFRESH",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            account_id="acct-fake",
            plan_type="plus",
            id_token=id_token(),
        )
    )
    provider = CodexProvider(muninn_home, http_client=server.client(), token_url=server.token_url)
    return provider.chat_model(spec_of("codex", effort)).model


def api_model(name: str, server: FakeApi, effort: str | None) -> Any:
    base_url = f"{server.url}/v1" if name == "openai" else server.url
    provider = ApiProvider(
        name,
        home=Path("unused-home"),
        environ={f"{name.upper()}_API_KEY": "not-a-real-key"},
        base_url=base_url,
    )
    return provider.chat_model(spec_of(name, effort)).model


@pytest.mark.parametrize("effort", EFFORTS)
def test_the_codex_login_sends_the_effort_of_the_spec_as_the_reasoning_effort(
    effort: str, muninn_home: Path, codex_server: FakeCodex
) -> None:
    codex_server.replies.append(text_reply("hello"))

    ask_sync(codex_model(muninn_home, codex_server, effort))

    assert codex_server.payloads()[0]["reasoning"]["effort"] == effort


def test_the_codex_login_sends_no_reasoning_effort_for_a_spec_without_one(
    muninn_home: Path, codex_server: FakeCodex
) -> None:
    codex_server.replies.append(text_reply("hello"))

    ask_sync(codex_model(muninn_home, codex_server, None))

    payload = codex_server.payloads()[0]
    assert "effort" not in payload.get("reasoning", {})
    assert "reasoning_effort" not in payload


@pytest.mark.parametrize("way", WAYS.values(), ids=WAYS.keys())
@pytest.mark.parametrize("effort", EFFORTS)
def test_the_openai_api_sends_the_effort_of_the_spec_as_the_reasoning_effort(
    way: Callable[[Any], Any], effort: str, api_server: FakeApi
) -> None:
    api_server.replies.append(openai_reply({"files": ["a.py"]}))

    way(api_model("openai", api_server, effort))

    assert api_server.requests[0].payload["reasoning"]["effort"] == effort


@pytest.mark.parametrize("way", WAYS.values(), ids=WAYS.keys())
def test_the_openai_api_sends_no_reasoning_effort_for_a_spec_without_one(
    way: Callable[[Any], Any], api_server: FakeApi
) -> None:
    api_server.replies.append(openai_reply({"files": ["a.py"]}))

    way(api_model("openai", api_server, None))

    payload = api_server.requests[0].payload
    assert "effort" not in payload.get("reasoning", {})
    assert "reasoning_effort" not in payload


@pytest.mark.parametrize("way", WAYS.values(), ids=WAYS.keys())
@pytest.mark.parametrize("effort", EFFORTS)
def test_the_anthropic_api_sends_the_effort_of_the_spec(
    way: Callable[[Any], Any], effort: str, api_server: FakeApi
) -> None:
    api_server.replies.append(anthropic_text_reply("hello"))

    way(api_model("anthropic", api_server, effort))

    assert api_server.requests[0].payload["output_config"]["effort"] == effort


@pytest.mark.parametrize("way", WAYS.values(), ids=WAYS.keys())
def test_the_anthropic_api_keeps_the_medium_effort_for_a_spec_without_one(
    way: Callable[[Any], Any], api_server: FakeApi
) -> None:
    api_server.replies.append(anthropic_text_reply("hello"))

    way(api_model("anthropic", api_server, None))

    assert api_server.requests[0].payload["output_config"]["effort"] == "medium"


@pytest.mark.parametrize("way", WAYS.values(), ids=WAYS.keys())
def test_the_effort_of_the_spec_does_not_replace_the_format_of_a_structured_answer(
    way: Callable[[Any], Any], api_server: FakeApi
) -> None:
    api_server.replies.append(anthropic_text_reply('{"files": ["a.py"]}'))
    model = api_model("anthropic", api_server, "high").with_structured_output(
        Answer, include_raw=True, method="json_schema"
    )

    way(model)

    output_config = api_server.requests[0].payload["output_config"]
    assert output_config["format"]["type"] == "json_schema"
    assert output_config["effort"] == "high"
