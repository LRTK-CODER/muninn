import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

import anthropic
import httpx
import openai
from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel
from langchain_core.outputs import ChatResult
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from muninn.core.errors import ModelCallError, ModelUnavailableError, UsageLimitError
from muninn.core.flow import ModelSpec
from muninn.core.models import Billing
from muninn.flow.ports import ChatModel, StructuredOutput

DEFAULT_TIMEOUT = 600.0
UNAUTHORIZED = 401


def read_dotenv(path: Path) -> dict[str, str]:
    """Read KEY=VALUE lines of an env file; a missing file has no values."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip().removeprefix("export ")
        key, separator, value = line.partition("=")
        if line.startswith("#") or not separator:
            continue
        value = value.strip()
        if value[:1] in {'"', "'"} and value.count(value[0]) >= 2:
            value = value[1 : value.index(value[0], 1)]
        else:
            value = value.split(" #", 1)[0].strip()
        values[key.strip()] = value
    return values


def _translate(error: Exception, variable: str) -> Exception:
    status = getattr(error, "status_code", None)
    if status == UNAUTHORIZED:
        return ModelCallError(f"the API rejected the key in {variable}; check it")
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


def _retry_after(response: httpx.Response | None) -> datetime | None:
    try:
        seconds = float(response.headers["retry-after"]) if response else None
    except (KeyError, ValueError):
        return None
    return None if seconds is None else datetime.now(UTC) + timedelta(seconds=seconds)


_API_ERRORS = (anthropic.APIError, openai.APIError, httpx.HTTPError)


class ApiChatAnthropic(ChatAnthropic):
    """ChatAnthropic with provider errors mapped to core errors."""

    key_variable: ClassVar[str] = "ANTHROPIC_API_KEY"

    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        try:
            return super()._generate(*args, **kwargs)
        except _API_ERRORS as error:
            raise _translate(error, self.key_variable) from error

    async def _agenerate(self, *args: Any, **kwargs: Any) -> ChatResult:
        try:
            return await super()._agenerate(*args, **kwargs)
        except _API_ERRORS as error:
            raise _translate(error, self.key_variable) from error


class ApiChatOpenAI(ChatOpenAI):
    """ChatOpenAI with provider errors mapped to core errors."""

    key_variable: ClassVar[str] = "OPENAI_API_KEY"

    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        try:
            return super()._generate(*args, **kwargs)
        except _API_ERRORS as error:
            raise _translate(error, self.key_variable) from error

    async def _agenerate(self, *args: Any, **kwargs: Any) -> ChatResult:
        try:
            return await super()._agenerate(*args, **kwargs)
        except _API_ERRORS as error:
            raise _translate(error, self.key_variable) from error


def _anthropic(name: str, key: str, base_url: str | None) -> BaseChatModel:
    return ApiChatAnthropic(
        model_name=name,
        stop=None,
        api_key=SecretStr(key),
        base_url=base_url,
        max_retries=0,
        timeout=DEFAULT_TIMEOUT,
    )


def _openai(name: str, key: str, base_url: str | None) -> BaseChatModel:
    return ApiChatOpenAI(
        model=name,
        api_key=SecretStr(key),
        base_url=base_url,
        max_retries=0,
        timeout=DEFAULT_TIMEOUT,
    )


@dataclass(frozen=True, slots=True)
class ApiKind:
    key_variable: str
    build: Callable[[str, str, str | None], BaseChatModel]
    structured_output: StructuredOutput


API_KINDS = {
    "anthropic": ApiKind(ApiChatAnthropic.key_variable, _anthropic, StructuredOutput.JSON_SCHEMA),
    "openai": ApiKind(ApiChatOpenAI.key_variable, _openai, StructuredOutput.STRICT_TOOL),
}


@dataclass(frozen=True, slots=True)
class ApiProvider:
    """Runs `anthropic:<model>` or `openai:<model>` through the official API with a key.

    The key comes from the environment, or else from `env_file`. It is read when a model
    is asked for, so a missing key stops a run before anything is recorded.
    """

    provider: str
    environ: Mapping[str, str] = field(default_factory=lambda: os.environ, repr=False)
    env_file: Path | None = None
    base_url: str | None = None

    def chat_model(self, spec: ModelSpec) -> ChatModel:
        kind = API_KINDS.get(spec.provider)
        if kind is None or spec.provider != self.provider:
            raise ModelUnavailableError(f"{spec} is not available through the API provider")
        key = self._key(kind.key_variable)
        if not key:
            raise ModelUnavailableError(
                f"{spec} needs an API key: set {kind.key_variable} in the environment or in .env"
            )
        return ChatModel(
            model=kind.build(spec.name, key, self.base_url),
            billing=Billing.API,
            structured_output=kind.structured_output,
        )

    def _key(self, variable: str) -> str:
        if value := self.environ.get(variable):
            return value
        return read_dotenv(self.env_file).get(variable, "") if self.env_file else ""
