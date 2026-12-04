import os
import re
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

import anthropic
import httpx
import openai
from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatResult
from langchain_openai import ChatOpenAI
from openai.types.responses import ResponseError
from pydantic import SecretStr

from muninn.adapters.api_keys import find_api_key
from muninn.adapters.model_retry import ResponseFailedError
from muninn.core.errors import LoginError, ModelCallError, ModelUnavailableError, UsageLimitError
from muninn.core.flow import Effort, ModelSpec
from muninn.core.models import Billing
from muninn.flow.failed_calls import ModelDeclinedError
from muninn.flow.ports import ChatModel, StructuredOutput

DEFAULT_TIMEOUT = 600.0
UNAUTHORIZED = 401
_ACCOUNT_LIMIT_WORDS = "You have reached your specified API usage limits"
_ACCESS_COMES_BACK = re.compile(
    r"You will regain access on (\d{4}-\d{2}-\d{2}) at (\d{2}:\d{2}) UTC"
)


def _translate(error: Exception, variable: str) -> Exception:
    status = getattr(error, "status_code", None)
    if status == UNAUTHORIZED:
        return ModelCallError(
            f"the API rejected the key; check {variable} or the saved key "
            "(replace it with `muninn auth login <provider>`)"
        )
    if (limit := _account_limit_message(error)) is not None:
        return _account_limit(limit, _request_id(error))
    message = getattr(error, "message", None) or str(error)
    if status == httpx.codes.TOO_MANY_REQUESTS:
        resets_at = _retry_after(getattr(error, "response", None))
        if resets_at is not None:
            return UsageLimitError(
                f"API rate limit reached; resets at {resets_at.astimezone():%Y-%m-%d %H:%M %Z}",
                resets_at,
            )
    if status is not None:
        return ModelCallError(f"the API returned status {status}: {message}")
    return ModelCallError(f"API call failed: {message}")


def _account_limit_message(error: Exception) -> str | None:
    """The message the Anthropic API gave for the error, when it holds the words of the account
    limit. The client's own `message` holds the whole body, so the body's `error` object is read."""
    if not isinstance(error, anthropic.APIStatusError) or not isinstance(error.body, dict):
        return None
    detail = error.body.get("error")
    message = detail.get("message") if isinstance(detail, dict) else None
    return message if isinstance(message, str) and _ACCOUNT_LIMIT_WORDS in message else None


def _request_id(error: Exception) -> str | None:
    body = getattr(error, "body", None)
    request_id = body.get("request_id") if isinstance(body, dict) else None
    if isinstance(request_id, str):
        return request_id
    from_header = getattr(error, "request_id", None)
    return from_header if isinstance(from_header, str) else None


def _account_limit(message: str, request_id: str | None) -> UsageLimitError:
    """The Anthropic API answers a reached account limit with a status 400 that carries no code and
    no header for it, so the words of the reply are the only mark, whatever its status."""
    found = _ACCESS_COMES_BACK.search(message)
    try:
        resets_at = (
            datetime.strptime(f"{found[1]} {found[2]}", "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
            if found
            else None
        )
    except ValueError:
        resets_at = None
    text = "the Anthropic account reached its usage limit"
    if resets_at is not None:
        text += f"; access comes back at {resets_at.astimezone():%Y-%m-%d %H:%M %Z}"
    if request_id is not None:
        text += f" (request {request_id})"
    return UsageLimitError(text, resets_at)


def _retry_after(response: httpx.Response | None) -> datetime | None:
    try:
        seconds = float(response.headers["retry-after"]) if response else None
    except (KeyError, ValueError):
        return None
    return None if seconds is None else datetime.now(UTC) + timedelta(seconds=seconds)


_API_ERRORS = (anthropic.APIError, openai.APIError, httpx.HTTPError)


def _failed_response(error: ValueError) -> ResponseFailedError | None:
    """LangChain raises a response the API answered as failed as a bare `ValueError` that holds the
    response's error."""
    if not error.args or not isinstance(error.args[0], ResponseError):
        return None
    return ResponseFailedError(error.args[0].code, error.args[0].message)


def _unreadable(error: Exception) -> ModelCallError:
    return ModelCallError(f"API call failed: the reply could not be read ({error})")


def _raise_if_failed_or_unreadable(error: Exception) -> None:
    """For the OpenAI model, on both ways of calling it: a response the API answered as failed
    keeps the provider's code. LangChain's OpenAI model attaches the HTTP response to any other
    error that comes after the reply arrived, so that is a reply that could not be read. An error
    with no response came from before the request was sent."""
    if isinstance(error, ValueError) and (failed := _failed_response(error)) is not None:
        raise ModelCallError(f"API call failed: {failed}") from failed
    if getattr(error, "response", None) is not None:
        raise _unreadable(error) from error


def _declined(reply: AIMessage) -> ModelDeclinedError:
    details = reply.response_metadata.get("stop_details")
    fields = details if isinstance(details, dict) else {}
    category, explanation = fields.get("category"), fields.get("explanation")
    return ModelDeclinedError(
        reply,
        category if isinstance(category, str) else None,
        explanation if isinstance(explanation, str) else None,
    )


_PROVIDER_ANSWERED: ContextVar[bool] = ContextVar("provider_answered", default=False)


class ApiChatAnthropic(ChatAnthropic):
    """ChatAnthropic with provider errors mapped to core errors.

    LangChain's Anthropic model attaches nothing to an error that comes after the reply arrived,
    so the model notes in `_PROVIDER_ANSWERED` that `_create` or `_acreate` returned. The note
    belongs to one call, because one model object serves several calls at once.

    LangChain's Anthropic model fills a count the reply does not give with zero, so a reply that
    gives no token counts would be written to the spending book as a reply that cost nothing.

    A reply whose stop reason is `refusal` is a declined call, not an empty answer: it raises
    `ModelDeclinedError`, which carries the reply, and is not mistaken for a reply that could not
    be read."""

    key_variable: ClassVar[str] = "ANTHROPIC_API_KEY"

    def _format_output(self, data: Any, **kwargs: Any) -> ChatResult:
        result = super()._format_output(data, **kwargs)
        usage = data.usage
        counts = (getattr(usage, "input_tokens", None), getattr(usage, "output_tokens", None))
        if not all(isinstance(count, int) for count in counts):
            for generation in result.generations:
                if isinstance(generation.message, AIMessage):
                    generation.message.usage_metadata = None
        reply = result.generations[0].message
        if isinstance(reply, AIMessage) and reply.response_metadata.get("stop_reason") == "refusal":
            raise _declined(reply)
        return result

    def _create(self, payload: dict[str, Any]) -> Any:
        raw_response = super()._create(payload)
        _PROVIDER_ANSWERED.set(True)
        return raw_response

    async def _acreate(self, payload: dict[str, Any]) -> Any:
        raw_response = await super()._acreate(payload)
        _PROVIDER_ANSWERED.set(True)
        return raw_response

    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        token = _PROVIDER_ANSWERED.set(False)
        try:
            return super()._generate(*args, **kwargs)
        except ModelDeclinedError:
            raise
        except _API_ERRORS as error:
            raise _translate(error, self.key_variable) from error
        except Exception as error:
            if _PROVIDER_ANSWERED.get():
                raise _unreadable(error) from error
            raise
        finally:
            _PROVIDER_ANSWERED.reset(token)

    async def _agenerate(self, *args: Any, **kwargs: Any) -> ChatResult:
        token = _PROVIDER_ANSWERED.set(False)
        try:
            return await super()._agenerate(*args, **kwargs)
        except ModelDeclinedError:
            raise
        except _API_ERRORS as error:
            raise _translate(error, self.key_variable) from error
        except Exception as error:
            if _PROVIDER_ANSWERED.get():
                raise _unreadable(error) from error
            raise
        finally:
            _PROVIDER_ANSWERED.reset(token)


class ApiChatOpenAI(ChatOpenAI):
    """ChatOpenAI with provider errors mapped to core errors."""

    key_variable: ClassVar[str] = "OPENAI_API_KEY"

    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        try:
            return super()._generate(*args, **kwargs)
        except _API_ERRORS as error:
            raise _translate(error, self.key_variable) from error
        except Exception as error:
            _raise_if_failed_or_unreadable(error)
            raise

    async def _agenerate(self, *args: Any, **kwargs: Any) -> ChatResult:
        try:
            return await super()._agenerate(*args, **kwargs)
        except _API_ERRORS as error:
            raise _translate(error, self.key_variable) from error
        except Exception as error:
            _raise_if_failed_or_unreadable(error)
            raise


def _anthropic(name: str, key: str, base_url: str | None, effort: Effort | None) -> BaseChatModel:
    return ApiChatAnthropic(
        model_name=name,
        stop=None,
        api_key=SecretStr(key),
        base_url=base_url,
        max_retries=0,
        timeout=DEFAULT_TIMEOUT,
        output_config={"effort": effort or "medium"},
        model_kwargs={"cache_control": {"type": "ephemeral"}},
    )


def _openai(name: str, key: str, base_url: str | None, effort: Effort | None) -> BaseChatModel:
    return ApiChatOpenAI(
        model=name,
        reasoning_effort=effort,
        api_key=SecretStr(key),
        base_url=base_url,
        max_retries=0,
        timeout=DEFAULT_TIMEOUT,
        use_responses_api=True,
    )


@dataclass(frozen=True, slots=True)
class ApiKind:
    key_variable: str
    build: Callable[[str, str, str | None, Effort | None], BaseChatModel]
    structured_output: StructuredOutput
    million_token_models: frozenset[str] = frozenset()


MILLION_TOKEN_SUMMARY_TRIGGER = 400_000
# Anthropic's models with a 1,000,000-token context window. A model that is not listed, such as
# claude-haiku-4-5 with 200,000 tokens, keeps the engine's trigger.
ANTHROPIC_MILLION_TOKEN_MODELS = frozenset(
    {
        "claude-fable-5-2",
        "claude-fable-5-1",
        "claude-fable-5",
        "claude-mythos-5-2",
        "claude-mythos-5-1",
        "claude-opus-5-5",
        "claude-opus-5",
        "claude-opus-4-8",
        "claude-opus-4-7",
        "claude-opus-4-6",
        "claude-sonnet-5-5",
        "claude-sonnet-5",
        "claude-sonnet-4-6",
        "claude-haiku-5-5",
    }
)

API_KINDS = {
    "anthropic": ApiKind(
        ApiChatAnthropic.key_variable,
        _anthropic,
        StructuredOutput.JSON_SCHEMA,
        ANTHROPIC_MILLION_TOKEN_MODELS,
    ),
    "openai": ApiKind(ApiChatOpenAI.key_variable, _openai, StructuredOutput.STRICT_TOOL),
}


@dataclass(frozen=True, slots=True)
class ApiProvider:
    """Runs `anthropic:<model>` or `openai:<model>` through the official API with a key.

    The key comes from the environment, or else from the saved `api.json` under `home`.
    It is read when a model is asked for, so a missing key stops a run before anything
    is recorded.
    """

    provider: str
    home: Path
    environ: Mapping[str, str] = field(default_factory=lambda: os.environ, repr=False)
    base_url: str | None = None

    def chat_model(self, spec: ModelSpec) -> ChatModel:
        kind = API_KINDS.get(spec.provider)
        if kind is None or spec.provider != self.provider:
            raise ModelUnavailableError(f"{spec} is not available through the API provider")
        try:
            found = find_api_key(self.home, self.provider, kind.key_variable, self.environ)
        except LoginError as error:
            raise ModelUnavailableError(str(error)) from error
        if found is None:
            raise ModelUnavailableError(
                f"{spec} needs an API key: set {kind.key_variable} in the environment "
                f"or run `muninn auth login {self.provider}`"
            )
        return ChatModel(
            model=kind.build(spec.name, found.value, self.base_url, spec.effort),
            billing=Billing.API,
            structured_output=kind.structured_output,
            summary_trigger_tokens=(
                MILLION_TOKEN_SUMMARY_TRIGGER if spec.name in kind.million_token_models else None
            ),
        )
