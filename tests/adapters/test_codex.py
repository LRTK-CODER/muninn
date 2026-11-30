import asyncio
import base64
import hashlib
import json
import socket
import stat
import threading
import urllib.parse
import urllib.request
import webbrowser
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from langchain_core.exceptions import ContextOverflowError
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langchain_openai import chatgpt_oauth
from langchain_openai.chat_models import codex as codex_library
from langchain_openai.chatgpt_oauth import _ChatGPTToken, _FileChatGPTOAuthTokenProvider
from pydantic import BaseModel

from fake_codex import (
    REVOKED_PATH,
    FakeCodex,
    Reply,
    batched_call_reply,
    call_reply,
    error_reply,
    failed_response_reply,
    fake_codex,
    flat_stream_error_reply,
    id_token,
    stream_error_reply,
    text_reply,
    usage_headers,
    usage_limit_reply,
    with_headers,
)
from folder_cases import list_files_tool, list_with_unencodable_name, strings_in
from muninn.adapters.agent_engine import LangChainAgentEngine
from muninn.adapters.codex import (
    CodexProvider,
    UsageRecorder,
    auth_path,
    codex_account,
    login_codex,
    logout_codex,
)
from muninn.core.errors import LoginError, ModelCallError, ModelUnavailableError, UsageLimitError
from muninn.core.flow import ModelSpec
from muninn.core.models import Billing
from muninn.core.usage import UsageWindow
from muninn.flow.failed_calls import may_have_been_billed
from muninn.flow.ports import AgentSpec, CallSource, RetryNotice

RESET_EPOCH = 1_900_000_000


@pytest.fixture
def server() -> Iterator[FakeCodex]:
    with fake_codex() as fake:
        yield fake


def log_in(home: Path, *, expires_in: timedelta = timedelta(hours=1)) -> None:
    _FileChatGPTOAuthTokenProvider(path=auth_path(home)).save(
        _ChatGPTToken(
            access_token="FAKE-ACCESS",
            refresh_token="FAKE-REFRESH",
            expires_at=datetime.now(UTC) + expires_in,
            account_id="acct-fake",
            plan_type="plus",
            id_token=id_token(),
        )
    )


@pytest.fixture
def provider(muninn_home: Path, server: FakeCodex) -> CodexProvider:
    log_in(muninn_home)
    return CodexProvider(muninn_home, http_client=server.client(), token_url=server.token_url)


def model_for(provider: CodexProvider) -> Any:
    return provider.chat_model(ModelSpec.parse("codex:gpt-fake")).model


class Finding(BaseModel):
    title: str
    severity: str


@tool
def read_file(path: str) -> str:
    """Read a file."""
    return path


@tool
def grep(pattern: str) -> str:
    """Search the code."""
    return pattern


def test_without_a_login_the_provider_says_how_to_log_in(muninn_home: Path) -> None:
    with pytest.raises(ModelUnavailableError, match="muninn auth login codex"):
        CodexProvider(muninn_home).chat_model(ModelSpec.parse("codex:gpt-fake"))


def test_other_providers_are_not_served(provider: CodexProvider) -> None:
    with pytest.raises(ModelUnavailableError, match="only codex"):
        provider.chat_model(ModelSpec.parse("anthropic:claude"))


def test_the_chat_model_is_billed_to_the_subscription(provider: CodexProvider) -> None:
    chat = provider.chat_model(ModelSpec.parse("codex:gpt-fake"))

    assert chat.billing is Billing.SUBSCRIPTION


def test_a_call_sends_the_codex_request_and_returns_text_and_usage(
    provider: CodexProvider, server: FakeCodex
) -> None:
    server.replies.append(text_reply("hello"))

    reply = model_for(provider).invoke([SystemMessage("You audit code."), HumanMessage("hi")])

    assert reply.text == "hello"
    assert reply.usage_metadata is not None
    assert (reply.usage_metadata["input_tokens"], reply.usage_metadata["output_tokens"]) == (10, 5)
    [seen] = server.requests
    assert seen.path.endswith("/responses")
    assert seen.headers["authorization"] == "Bearer FAKE-ACCESS"
    assert seen.headers["chatgpt-account-id"] == "acct-fake"
    assert "originator" in seen.headers
    body = seen.payload
    assert body["model"] == "gpt-fake"
    assert body["instructions"] == "You audit code."
    assert [item["role"] for item in body["input"]] == ["user"]
    assert body["stream"] is True
    assert body["store"] is False
    assert body["include"] == ["reasoning.encrypted_content"]
    assert "max_output_tokens" not in body
    assert "temperature" not in body


def test_a_tool_call_round_trips(provider: CodexProvider, server: FakeCodex) -> None:
    server.replies.extend([call_reply("read_file", {"path": "app.py"}), text_reply("done")])
    chat = model_for(provider).bind_tools([read_file])
    question = [SystemMessage("audit"), HumanMessage("look at app.py")]

    asked = chat.invoke(question)
    answered = chat.invoke(
        [*question, asked, ToolMessage("print(1)", tool_call_id=asked.tool_calls[0]["id"])]
    )

    assert asked.tool_calls[0]["name"] == "read_file"
    assert asked.tool_calls[0]["args"] == {"path": "app.py"}
    assert answered.text == "done"
    types = [item.get("type") for item in server.payloads()[-1]["input"]]
    assert types == ["message", "function_call", "function_call_output"]


def test_a_tool_reply_that_names_a_file_that_is_not_utf8_reaches_the_model_escaped(
    provider: CodexProvider, server: FakeCodex, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "source").mkdir()
    list_with_unencodable_name(monkeypatch, tmp_path / "source")
    listing = list_files_tool(tmp_path / "source").invoke({})
    server.replies.append(text_reply("done"))
    asked = AIMessage(
        "", tool_calls=[{"name": "list_files", "args": {}, "id": "call_1", "type": "tool_call"}]
    )

    model_for(provider).invoke(
        [
            SystemMessage("audit"),
            HumanMessage("look"),
            asked,
            ToolMessage(listing, tool_call_id="call_1"),
        ]
    )

    texts = list(strings_in(server.payloads()[-1]))
    assert any("notes\\udcff.txt" in text for text in texts)
    assert not any("\udcff" in text for text in texts)


def test_calls_batched_in_one_reply_keep_their_arguments(
    provider: CodexProvider, server: FakeCodex
) -> None:
    server.replies.append(
        batched_call_reply([("read_file", {"path": "app.py"}), ("grep", {"pattern": "login"})])
    )
    chat = model_for(provider).bind_tools([read_file, grep])

    asked = chat.invoke([SystemMessage("audit"), HumanMessage("look around")])

    assert [(call["name"], call["args"]) for call in asked.tool_calls] == [
        ("read_file", {"path": "app.py"}),
        ("grep", {"pattern": "login"}),
    ]


def test_a_single_call_keeps_its_arguments_exactly_once(
    provider: CodexProvider, server: FakeCodex
) -> None:
    server.replies.append(call_reply("read_file", {"path": "app.py"}))
    chat = model_for(provider).bind_tools([read_file])

    asked = chat.invoke([SystemMessage("audit"), HumanMessage("look at app.py")])

    assert [(call["name"], call["args"]) for call in asked.tool_calls] == [
        ("read_file", {"path": "app.py"})
    ]


def test_structured_output_works_through_function_calling(
    provider: CodexProvider, server: FakeCodex
) -> None:
    server.replies.append(call_reply("Finding", {"title": "SQLi", "severity": "high"}))
    chat = model_for(provider).with_structured_output(
        Finding, method="function_calling", include_raw=True
    )

    answer = chat.invoke([SystemMessage("audit"), HumanMessage("report")])

    assert answer["parsed"] == Finding(title="SQLi", severity="high")
    assert answer["parsing_error"] is None
    [tool_spec] = server.payloads()[0]["tools"]
    assert tool_spec["name"] == "Finding"


def test_a_usage_limit_becomes_a_core_error_with_its_reset_time_and_is_not_retried(
    provider: CodexProvider, server: FakeCodex
) -> None:
    server.replies.append(usage_limit_reply(RESET_EPOCH))

    with pytest.raises(UsageLimitError, match="usage limit reached") as raised:
        model_for(provider).invoke([HumanMessage("x")])

    assert raised.value.resets_at == datetime.fromtimestamp(RESET_EPOCH, tz=UTC)
    assert datetime.fromtimestamp(RESET_EPOCH, UTC).astimezone().strftime(
        "%Y-%m-%d %H:%M %Z"
    ) in str(raised.value)
    assert len(server.requests) == 1


def test_a_usage_limit_sent_as_a_stream_error_event_maps_too(
    provider: CodexProvider, server: FakeCodex
) -> None:
    server.replies.append(
        stream_error_reply(
            {"type": "usage_limit_reached", "message": "limit", "resets_at": RESET_EPOCH}
        )
    )

    with pytest.raises(UsageLimitError) as raised:
        model_for(provider).invoke([HumanMessage("x")])

    assert raised.value.resets_at == datetime.fromtimestamp(RESET_EPOCH, tz=UTC)


def test_a_usage_limit_without_a_reset_time_still_maps(
    provider: CodexProvider, server: FakeCodex
) -> None:
    server.replies.append(error_reply(429, {"type": "usage_limit_reached", "message": "limit"}))

    with pytest.raises(UsageLimitError, match="reset time unknown") as raised:
        model_for(provider).invoke([HumanMessage("x")])

    assert raised.value.resets_at is None


def test_a_server_error_becomes_a_model_call_error_and_is_not_retried(
    provider: CodexProvider, server: FakeCodex
) -> None:
    server.replies.append(error_reply(500, {"message": "boom"}))

    with pytest.raises(ModelCallError, match="status 500: boom"):
        model_for(provider).invoke([HumanMessage("x")])

    assert len(server.requests) == 1


CONTEXT_OVERFLOW = {
    "type": "invalid_request_error",
    "code": "context_length_exceeded",
    "message": "Your input exceeds the context window of this model.",
}


def test_a_context_overflow_sent_as_a_stream_error_event_keeps_langchains_overflow_error_as_cause(
    provider: CodexProvider, server: FakeCodex
) -> None:
    server.replies.append(stream_error_reply(CONTEXT_OVERFLOW))

    with pytest.raises(ModelCallError, match="exceeds the context window") as raised:
        model_for(provider).invoke([HumanMessage("x")])

    assert isinstance(raised.value.__cause__, ContextOverflowError)


def test_a_context_overflow_sent_with_status_400_keeps_the_providers_code_on_its_cause(
    provider: CodexProvider, server: FakeCodex
) -> None:
    server.replies.append(error_reply(400, CONTEXT_OVERFLOW))

    with pytest.raises(ModelCallError, match="status 400") as raised:
        model_for(provider).invoke([HumanMessage("x")])

    assert getattr(raised.value.__cause__, "code", None) == "context_length_exceeded"


def test_other_rate_limits_are_not_usage_limits(provider: CodexProvider, server: FakeCodex) -> None:
    server.replies.append(error_reply(429, {"type": "rate_limit_exceeded", "message": "slow"}))

    with pytest.raises(ModelCallError, match="status 429: slow"):
        model_for(provider).invoke([HumanMessage("x")])


def test_a_rejected_login_tells_the_user_to_log_in_again(
    provider: CodexProvider, server: FakeCodex
) -> None:
    server.replies.append(error_reply(401, {"message": "expired"}))

    with pytest.raises(ModelCallError, match="muninn auth login codex"):
        model_for(provider).invoke([HumanMessage("x")])


def test_a_revoked_refresh_token_tells_the_user_to_log_in_again(
    muninn_home: Path, server: FakeCodex
) -> None:
    log_in(muninn_home, expires_in=timedelta(minutes=1))
    bad_token_url = f"http://127.0.0.1:{server.port}{REVOKED_PATH}"
    chat = CodexProvider(muninn_home, server.client(), bad_token_url)

    with pytest.raises(ModelCallError, match="muninn auth login codex"):
        model_for(chat).invoke([HumanMessage("x")])


def revoked_login_chat(muninn_home: Path, server: FakeCodex) -> Any:
    log_in(muninn_home, expires_in=timedelta(minutes=1))
    bad_token_url = f"http://127.0.0.1:{server.port}{REVOKED_PATH}"
    return model_for(CodexProvider(muninn_home, server.client(), bad_token_url))


def test_a_login_that_cannot_be_refreshed_costs_nothing(
    muninn_home: Path, server: FakeCodex
) -> None:
    with pytest.raises(ModelCallError, match="muninn auth login codex") as raised:
        revoked_login_chat(muninn_home, server).invoke([HumanMessage("x")])

    assert not may_have_been_billed(raised.value), "no request reached the model"
    assert server.requests == []


def test_a_login_that_cannot_be_refreshed_costs_nothing_when_the_call_is_async(
    muninn_home: Path, server: FakeCodex
) -> None:
    async def call() -> None:
        await revoked_login_chat(muninn_home, server).ainvoke([HumanMessage("x")])

    with pytest.raises(ModelCallError, match="muninn auth login codex") as raised:
        asyncio.run(call())

    assert not may_have_been_billed(raised.value), "no request reached the model"
    assert server.requests == []


def test_a_read_timeout_of_a_call_stays_a_call_that_may_have_been_billed(
    muninn_home: Path, server: FakeCodex
) -> None:
    log_in(muninn_home)

    def time_out(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("read timed out", request=request)

    client = httpx.Client(transport=httpx.MockTransport(time_out))
    chat = model_for(CodexProvider(muninn_home, client, server.token_url))

    with pytest.raises(ModelCallError) as raised:
        chat.invoke([HumanMessage("x")])

    assert may_have_been_billed(raised.value), "a reply that never came may have been billed"


def test_an_expiring_token_is_refreshed_once_and_the_new_one_is_sent_and_saved(
    muninn_home: Path, server: FakeCodex
) -> None:
    log_in(muninn_home, expires_in=timedelta(minutes=1))
    chat = model_for(CodexProvider(muninn_home, server.client(), server.token_url))
    server.replies.extend([text_reply("one"), text_reply("two")])

    chat.invoke([HumanMessage("x")])
    chat.invoke([HumanMessage("y")])

    assert server.token_requests == [
        {
            "grant_type": "refresh_token",
            "refresh_token": "FAKE-REFRESH",
            "client_id": chatgpt_oauth.CHATGPT_CLIENT_ID,
        }
    ]
    assert [seen.headers["authorization"] for seen in server.requests] == [
        "Bearer FAKE-ACCESS-1"
    ] * 2
    saved = json.loads(auth_path(muninn_home).read_text())
    assert saved["refresh_token"] == "FAKE-REFRESH-1"
    assert stat.S_IMODE(auth_path(muninn_home).stat().st_mode) == 0o600


def test_building_the_model_does_not_leak_the_library_warning(
    provider: CodexProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(codex_library, "_experimental_warning_emitted", False)

    model_for(provider)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_login_runs_the_pkce_flow_and_saves_a_private_token(
    muninn_home: Path,
    server: FakeCodex,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(chatgpt_oauth, "CHATGPT_TOKEN_URL", server.token_url)
    opened: list[dict[str, str]] = []

    def browser(url: str) -> bool:
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        opened.append(query)
        callback = f"{query['redirect_uri']}?code=FAKE-CODE&state={query['state']}"
        loopback = callback.replace("localhost", "127.0.0.1")
        threading.Timer(0.2, lambda: urllib.request.urlopen(loopback, timeout=5).read()).start()  # noqa: S310
        return True

    monkeypatch.setattr(webbrowser, "open", browser)

    account = login_codex(muninn_home, port=free_port(), timeout=20)

    [query] = opened
    assert query["code_challenge_method"] == "S256"
    assert query["redirect_uri"].startswith("http://localhost:")
    [exchange] = server.token_requests
    assert exchange["grant_type"] == "authorization_code"
    assert exchange["code"] == "FAKE-CODE"
    digest = hashlib.sha256(exchange["code_verifier"].encode()).digest()
    assert base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == query["code_challenge"]
    assert (account.email, account.plan_type, account.account_id) == (
        "dev@example.test",
        "plus",
        "acct-fake",
    )
    assert stat.S_IMODE(auth_path(muninn_home).stat().st_mode) == 0o600
    assert "https://auth.openai.com/oauth/authorize?" in capsys.readouterr().out


def test_login_reports_a_busy_port_as_a_login_error(muninn_home: Path) -> None:
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = int(busy.getsockname()[1])

        with pytest.raises(LoginError, match="Could not bind"):
            login_codex(muninn_home, open_browser=False, port=port, timeout=1)


def test_the_account_is_read_without_refreshing_and_logout_deletes_the_token(
    muninn_home: Path, server: FakeCodex
) -> None:
    assert codex_account(muninn_home) is None
    assert logout_codex(muninn_home) is False
    log_in(muninn_home, expires_in=timedelta(seconds=1))

    account = codex_account(muninn_home)

    assert account is not None
    assert (account.email, account.plan_type) == ("dev@example.test", "plus")
    assert server.token_requests == []
    assert logout_codex(muninn_home) is True
    assert not auth_path(muninn_home).exists()


def test_a_corrupt_token_file_is_reported_not_treated_as_logged_out(muninn_home: Path) -> None:
    auth_path(muninn_home).parent.mkdir(parents=True)
    auth_path(muninn_home).write_text("{not json")

    with pytest.raises(LoginError, match="not valid JSON"):
        codex_account(muninn_home)


PRIMARY = (300, 8, 1_794_719_183)
SECONDARY = (10080, 100, 1_794_714_284)


def seen_windows() -> tuple[UsageWindow, ...]:
    return (
        UsageWindow(300, 0.08, datetime.fromtimestamp(1_794_719_183, tz=UTC)),
        UsageWindow(10080, 1.0, datetime.fromtimestamp(1_794_714_284, tz=UTC)),
    )


def test_usage_is_not_measured_before_any_response(provider: CodexProvider) -> None:
    chat = provider.chat_model(ModelSpec.parse("codex:gpt-fake"))

    assert chat.usage() is None


def test_a_streamed_reply_reports_the_usage_in_its_headers(
    provider: CodexProvider, server: FakeCodex
) -> None:
    server.replies.append(with_headers(text_reply("hi"), usage_headers(PRIMARY, SECONDARY)))
    chat = provider.chat_model(ModelSpec.parse("codex:gpt-fake"))

    chat.model.invoke([HumanMessage("hi")])

    assert chat.usage() == seen_windows()


def test_a_usage_limit_response_still_reports_the_usage(
    provider: CodexProvider, server: FakeCodex
) -> None:
    server.replies.append(
        with_headers(usage_limit_reply(RESET_EPOCH), usage_headers(PRIMARY, SECONDARY))
    )
    chat = provider.chat_model(ModelSpec.parse("codex:gpt-fake"))

    with pytest.raises(UsageLimitError):
        chat.model.invoke([HumanMessage("x")])

    assert chat.usage() == seen_windows()


def test_a_response_without_usage_keeps_the_last_reading(
    provider: CodexProvider, server: FakeCodex
) -> None:
    server.replies.extend(
        [with_headers(text_reply("one"), usage_headers(PRIMARY, SECONDARY)), text_reply("two")]
    )
    chat = provider.chat_model(ModelSpec.parse("codex:gpt-fake"))

    chat.model.invoke([HumanMessage("a")])
    chat.model.invoke([HumanMessage("b")])

    assert chat.usage() == seen_windows()


def test_models_of_one_provider_share_the_latest_reading(
    provider: CodexProvider, server: FakeCodex
) -> None:
    server.replies.append(with_headers(text_reply("hi"), usage_headers(PRIMARY, SECONDARY)))
    first = provider.chat_model(ModelSpec.parse("codex:gpt-fake"))
    second = provider.chat_model(ModelSpec.parse("codex:gpt-other"))

    first.model.invoke([HumanMessage("hi")])

    assert second.usage() == seen_windows()
    assert len(provider.http_client.event_hooks["response"]) == 1  # type: ignore[union-attr]


def test_the_default_client_is_watched_too(muninn_home: Path) -> None:
    log_in(muninn_home)
    provider = CodexProvider(muninn_home)

    chat: Any = provider.chat_model(ModelSpec.parse("codex:gpt-fake")).model

    assert provider.recorder.on_response in chat.root_client._client.event_hooks["response"]


def test_only_model_responses_are_read() -> None:
    recorder = UsageRecorder()
    headers = usage_headers(PRIMARY, SECONDARY)
    refresh = httpx.Response(
        200, headers=headers, request=httpx.Request("POST", "https://auth.example.test/oauth/token")
    )
    model = httpx.Response(
        200,
        headers=headers,
        request=httpx.Request("POST", "https://chatgpt.example.test/backend-api/codex/responses"),
    )

    recorder.on_response(refresh)
    assert recorder.latest is None
    recorder.on_response(model)
    assert recorder.latest == seen_windows()


def test_a_proxy_from_the_environment_still_builds_a_model(
    muninn_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_PROXY", "http://127.0.0.1:9")
    log_in(muninn_home)

    chat = CodexProvider(muninn_home).chat_model(ModelSpec.parse("codex:gpt-fake"))

    assert chat.usage() is None


def test_a_response_failed_event_becomes_a_model_call_error_with_the_providers_code_as_cause(
    provider: CodexProvider, server: FakeCodex
) -> None:
    server.replies.append(failed_response_reply("server_error", "The server had an error"))

    with pytest.raises(ModelCallError, match="The server had an error") as raised:
        model_for(provider).invoke([HumanMessage("x")])

    assert getattr(raised.value.__cause__, "code", None) == "server_error"
    assert len(server.requests) == 1


class NoCalls:
    def starting(self, conversation: str, source: CallSource, sent: Sequence[BaseMessage]) -> None:
        pass

    def finished(self, conversation: str, source: CallSource, received: AIMessage) -> None:
        pass

    def retrying(self, conversation: str, notice: RetryNotice) -> None:
        pass

    def cost_unknown(self, conversation: str) -> None:
        pass

    def declined(self, conversation: str, source: CallSource, error: ModelCallError) -> None:
        pass

    def replied(self, conversation: str, reply: ToolMessage) -> None:
        pass


def test_a_response_failed_event_with_a_server_error_is_tried_again_by_the_audit_engine(
    provider: CodexProvider, server: FakeCodex
) -> None:
    server.replies += [failed_response_reply("server_error"), text_reply("done")]
    sleeps: list[float] = []
    chat = provider.chat_model(ModelSpec.parse("codex:gpt-fake"))
    conversation = LangChainAgentEngine(sleep=sleeps.append).open(
        AgentSpec("main", chat, "You are the agent.", []), NoCalls()
    )

    assert conversation.send("Start.") == "done"

    assert sleeps == [5.0]
    assert len(server.requests) == 2


@pytest.mark.parametrize(
    "reply",
    [
        stream_error_reply({"code": "server_error", "message": "The server had an error"}),
        flat_stream_error_reply("server_error", "The server had an error"),
    ],
    ids=["nested", "flat"],
)
def test_a_stream_error_event_with_a_server_error_is_tried_again_by_the_audit_engine(
    provider: CodexProvider, server: FakeCodex, reply: Reply
) -> None:
    server.replies += [reply, text_reply("done")]
    sleeps: list[float] = []
    chat = provider.chat_model(ModelSpec.parse("codex:gpt-fake"))
    conversation = LangChainAgentEngine(sleep=sleeps.append).open(
        AgentSpec("main", chat, "You are the agent.", []), NoCalls()
    )

    assert conversation.send("Start.") == "done"

    assert sleeps == [5.0]
    assert len(server.requests) == 2


@pytest.mark.parametrize(
    "reply",
    [
        stream_error_reply({"code": "invalid_prompt", "message": "refused"}),
        flat_stream_error_reply("invalid_prompt", "refused"),
    ],
    ids=["nested", "flat"],
)
def test_a_stream_error_event_that_waiting_cannot_fix_ends_the_call_at_once(
    provider: CodexProvider, server: FakeCodex, reply: Reply
) -> None:
    server.replies += [reply, text_reply("done")]
    sleeps: list[float] = []
    chat = provider.chat_model(ModelSpec.parse("codex:gpt-fake"))
    conversation = LangChainAgentEngine(sleep=sleeps.append).open(
        AgentSpec("main", chat, "You are the agent.", []), NoCalls()
    )

    with pytest.raises(ModelCallError, match="refused"):
        conversation.send("Start.")

    assert sleeps == []
    assert len(server.requests) == 1
