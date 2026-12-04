import math
import os
import warnings
from collections.abc import AsyncIterator, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import httpx
import openai
from langchain_core.outputs import ChatGenerationChunk
from langchain_openai import chatgpt_oauth
from langchain_openai.chat_models.codex import _ChatOpenAICodex
from langchain_openai.chatgpt_oauth import (
    _ChatGPTOAuthRefreshError,
    _FileChatGPTOAuthTokenProvider,
)
from openai.types.responses import ResponseFunctionCallArgumentsDeltaEvent
from pydantic import model_validator

from muninn.adapters.model_retry import ResponseFailedError
from muninn.core.errors import LoginError, ModelCallError, ModelUnavailableError, UsageLimitError
from muninn.core.flow import ModelSpec
from muninn.core.models import Billing
from muninn.core.usage import Usage, UsageWindow
from muninn.flow.ports import ChatModel

CALLBACK_PORT = chatgpt_oauth.DEFAULT_REDIRECT_PORT
LOGIN_COMMAND = "muninn auth login codex"
USAGE_LIMIT = "usage_limit_reached"
USAGE_SLOTS = ("primary", "secondary")
MODEL_ENDPOINT_SUFFIX = "/codex/responses"
DEFAULT_TIMEOUT = httpx.Timeout(600.0, connect=5.0)


def auth_path(home: Path) -> Path:
    return home / "auth" / "codex.json"


class CodexChatModel(_ChatOpenAICodex):
    """The library's Codex chat model with provider errors mapped to core errors.

    The Codex backend only accepts streaming requests, so every call goes through
    `_stream` or `_astream`.
    """

    @model_validator(mode="after")
    def _keep_batched_call_arguments(self) -> Self:
        # langchain-openai builds tool call arguments only from argument delta events,
        # and the Codex backend sends none when a reply holds several calls.
        responses = self.root_client.responses
        create = responses.create
        responses.create = lambda **payload: _WithArgumentDeltas(create(**payload))
        return self

    def _stream(self, *args: Any, **kwargs: Any) -> Iterator[ChatGenerationChunk]:
        try:
            yield from super()._stream(*args, **kwargs)
        except _ChatGPTOAuthRefreshError as error:
            raise _translate(error) from None
        except (openai.APIError, httpx.HTTPError) as error:
            raise _translate(error) from error
        except ResponseFailedError as error:
            raise ModelCallError(f"Codex call failed: {error}") from error

    async def _astream(self, *args: Any, **kwargs: Any) -> AsyncIterator[ChatGenerationChunk]:
        try:
            async for chunk in super()._astream(*args, **kwargs):
                yield chunk
        except _ChatGPTOAuthRefreshError as error:
            raise _translate(error) from None
        except (openai.APIError, httpx.HTTPError) as error:
            raise _translate(error) from error


class _WithArgumentDeltas:
    def __init__(self, stream: Any) -> None:
        self._stream = stream

    def __enter__(self) -> Self:
        self._stream.__enter__()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._stream.__exit__(exc_type, exc, traceback)

    def close(self) -> None:
        self._stream.close()

    def __iter__(self) -> Iterator[Any]:
        with_deltas: set[str] = set()
        for event in self._stream:
            if event.type == "response.failed" and event.response.error is not None:
                error = event.response.error
                raise ResponseFailedError(error.code, error.message)
            if event.type == "error" and event.code is not None:
                raise ResponseFailedError(event.code, event.message)
            if event.type == "response.function_call_arguments.delta":
                with_deltas.add(event.item_id)
            elif (
                event.type == "response.function_call_arguments.done"
                and event.item_id not in with_deltas
            ):
                yield ResponseFunctionCallArgumentsDeltaEvent(
                    type="response.function_call_arguments.delta",
                    item_id=event.item_id,
                    output_index=event.output_index,
                    delta=event.arguments,
                    sequence_number=event.sequence_number,
                )
            yield event


def _translate(error: Exception) -> Exception:
    if isinstance(error, _ChatGPTOAuthRefreshError):
        return ModelCallError(f"the Codex login could not be refreshed; run `{LOGIN_COMMAND}`")
    if isinstance(error, openai.APIError):
        body = error.body if isinstance(error.body, dict) else {}
        message = str(body.get("message") or error)
        status = error.status_code if isinstance(error, openai.APIStatusError) else None
        if body.get("type") == USAGE_LIMIT:
            return _usage_limit(body)
        if status == 401:
            return ModelCallError(f"Codex rejected the login ({message}); run `{LOGIN_COMMAND}`")
        if status is not None:
            return ModelCallError(f"Codex returned status {status}: {message}")
    return ModelCallError(f"Codex call failed: {error}")


def _usage_limit(body: dict[str, Any]) -> UsageLimitError:
    resets_at = _resets_at(body)
    when = (
        f"resets at {resets_at.astimezone():%Y-%m-%d %H:%M %Z}"
        if resets_at
        else "reset time unknown"
    )
    return UsageLimitError(f"ChatGPT usage limit reached; {when}", resets_at)


def _resets_at(body: dict[str, Any]) -> datetime | None:
    at, after = body.get("resets_at"), body.get("resets_in_seconds")
    if isinstance(at, int | float):
        return datetime.fromtimestamp(at, tz=UTC)
    if isinstance(after, int | float):
        return datetime.now(UTC) + timedelta(seconds=after)
    return None


def codex_usage(headers: Mapping[str, str]) -> Usage | None:
    """Read the usage windows of a Codex response, or None when they cannot be trusted.

    Codex sends both slots on every response and zeroes the length of a window the
    plan does not have. A response missing a slot, or with any unreadable value, is
    treated as not measured instead of trusting part of it.
    """
    windows: list[UsageWindow] = []
    for slot in USAGE_SLOTS:
        prefix = f"x-codex-{slot}"
        minutes_text = headers.get(f"{prefix}-window-minutes")
        if minutes_text is None or not minutes_text.isdecimal():
            return None
        minutes = int(minutes_text)
        if minutes == 0:
            continue
        ratio = _percent_ratio(headers.get(f"{prefix}-used-percent"))
        resets_at = _epoch(headers.get(f"{prefix}-reset-at"))
        if ratio is None or resets_at is None:
            return None
        windows.append(UsageWindow(minutes, ratio, resets_at))
    return tuple(windows)


def _percent_ratio(text: str | None) -> float | None:
    if text is None:
        return None
    try:
        value = float(text) / 100
    except ValueError:
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _epoch(text: str | None) -> datetime | None:
    if text is None:
        return None
    try:
        return datetime.fromtimestamp(float(text), UTC)
    except (OverflowError, OSError, ValueError):
        return None


class UsageRecorder:
    """Keeps the latest usage a client has seen on a Codex model response.

    The token refresh may share the client, so only model responses are read.
    Responses without readable usage leave the last reading in place.
    """

    def __init__(self) -> None:
        self.latest: Usage | None = None

    def on_response(self, response: httpx.Response) -> None:
        if not response.request.url.path.endswith(MODEL_ENDPOINT_SUFFIX):
            return
        usage = codex_usage(response.headers)
        if usage is not None:
            self.latest = usage

    def watch(self, client: httpx.Client) -> None:
        hooks = client.event_hooks["response"]
        if self.on_response not in hooks:
            hooks.append(self.on_response)


@dataclass(frozen=True, slots=True)
class CodexProvider:
    home: Path
    http_client: httpx.Client | None = None
    token_url: str = chatgpt_oauth.CHATGPT_TOKEN_URL
    recorder: UsageRecorder = field(default_factory=UsageRecorder)

    def chat_model(self, spec: ModelSpec) -> ChatModel:
        if spec.provider != "codex":
            raise ModelUnavailableError(
                f"{spec} is not available: only codex:<model> can run for now"
            )
        path = auth_path(self.home)
        if not path.exists():
            raise ModelUnavailableError(f"not logged in to Codex; run `{LOGIN_COMMAND}` first")
        tokens = _FileChatGPTOAuthTokenProvider(path=path, token_url=self.token_url)
        client = self.http_client or httpx.Client(
            timeout=DEFAULT_TIMEOUT, proxy=os.environ.get("OPENAI_PROXY") or None
        )
        self.recorder.watch(client)
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="`_ChatOpenAICodex` is experimental")
            model = CodexChatModel(
                model=spec.name,
                token_provider=tokens,
                http_client=client,
                openai_proxy=None,
                max_retries=0,
                include=["reasoning.encrypted_content"],
                reasoning_effort=spec.effort,
            )
        return ChatModel(
            model=model, billing=Billing.SUBSCRIPTION, usage=lambda: self.recorder.latest
        )


@dataclass(frozen=True, slots=True)
class CodexAccount:
    email: str | None
    plan_type: str | None
    account_id: str | None
    expires_at: datetime


def login_codex(
    home: Path, *, open_browser: bool = True, port: int = CALLBACK_PORT, timeout: float = 300.0
) -> CodexAccount:
    try:
        chatgpt_oauth.login_chatgpt(
            store_path=auth_path(home), port=port, open_browser=open_browser, timeout=timeout
        )
    except (RuntimeError, TimeoutError, httpx.HTTPError) as error:
        raise LoginError(f"Codex login failed: {error}") from error
    account = codex_account(home)
    if account is None:
        raise LoginError("Codex login finished but no token was saved")
    return account


def codex_account(home: Path) -> CodexAccount | None:
    """Read the stored login without refreshing it, or return None when logged out."""
    path = auth_path(home)
    try:
        token = _FileChatGPTOAuthTokenProvider(path=path)._read_from_disk()
    except RuntimeError as error:
        raise LoginError(f"{error} Or run `muninn auth logout` and log in again.") from error
    if token is None:
        return None
    claims = chatgpt_oauth.decode_jwt_claims(token.id_token or "")
    email = claims.get("email")
    return CodexAccount(
        email=email if isinstance(email, str) else None,
        plan_type=token.plan_type,
        account_id=token.account_id,
        expires_at=token.expires_at,
    )


def logout_codex(home: Path) -> bool:
    path = auth_path(home)
    if not path.exists():
        return False
    path.unlink()
    return True
