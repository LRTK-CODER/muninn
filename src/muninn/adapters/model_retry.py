import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import anthropic
import httpx
import openai
from langchain_core.exceptions import ContextOverflowError

from muninn.core.errors import ModelCallError, UsageLimitError
from muninn.flow.ports import CallSource, ModelCalls, RetryNotice

RETRY_WAITS = (5.0, 10.0, 20.0, 40.0, 60.0)
RETRIED_STATUSES = frozenset({408, 409, 429})
FIRST_SERVER_ERROR = 500
GATEWAY_TIMEOUT = 504
QUOTA_USED_UP_CODE = "insufficient_quota"
TRANSIENT_RESPONSE_CODES = frozenset({"server_error", "rate_limit_exceeded"})
_CONNECTION_ERRORS = (httpx.TransportError, openai.APIConnectionError, anthropic.APIConnectionError)
_NEVER_SENT = frozenset({"ConnectError", "ConnectTimeout", "PoolTimeout"})
_HTTP_LIBRARIES = frozenset({"httpx", "httpx2"})


class ResponseFailedError(Exception):
    """A response the provider answered with, or streamed as, a failure that has no HTTP status. It
    is the cause of the `ModelCallError` an adapter raises for it, and keeps the provider's code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def wait_at_least(error: Exception, longest_wait: float) -> float | None:
    """How many seconds to wait before trying a failed call again, or None when waiting will not
    help.

    Only an error that has the provider's error as its cause is ever tried again. That cause says
    whether the failure looks transient, and a delay the provider asked for in its response
    headers sets the least wait. A usage limit is waited out only when it resets within
    `longest_wait`, and so is the provider's own delay for it when the response holds one. A
    response that says `x-should-retry: false` is never tried again.
    """
    cause = error.__cause__
    if cause is None or not isinstance(error, ModelCallError | UsageLimitError):
        return None
    if (
        isinstance(cause, ContextOverflowError)
        or getattr(cause, "code", None) == QUOTA_USED_UP_CODE
    ):
        return None
    if _vetoed(cause):
        return None
    delay = _delay_asked_for(cause)
    if isinstance(error, UsageLimitError):
        if error.resets_at is None:
            return None
        remaining = max((error.resets_at - datetime.now(UTC)).total_seconds(), 0.0)
        floor = max(remaining, delay or 0.0)
        return floor if floor <= longest_wait else None
    status = getattr(cause, "status_code", None)
    if status is None:
        return 0.0 if _is_transient_without_status(cause) else None
    if status not in RETRIED_STATUSES and status < FIRST_SERVER_ERROR:
        return None
    if delay is None:
        return 0.0
    return delay if delay <= longest_wait else None


def may_have_been_billed(error: Exception) -> bool:
    """Whether the provider may have processed the request of a failed call. A failure the provider
    reported itself (an HTTP status other than a gateway timeout, or a failed response that
    carries the provider's code), one the provider refused as too long, one that happened before
    the request was sent, and one with no provider error behind it did not cost anything."""
    cause = error.__cause__
    if (
        cause is None
        or not isinstance(error, ModelCallError | UsageLimitError)
        or isinstance(cause, ContextOverflowError)
    ):
        return False
    status = getattr(cause, "status_code", None)
    if status is not None:
        return bool(status == GATEWAY_TIMEOUT)
    if isinstance(getattr(cause, "code", None), str):
        return False
    while cause is not None:
        if _failed_to_connect(cause):
            return False
        cause = cause.__cause__
    return True


def _failed_to_connect(error: BaseException) -> bool:
    # The OpenAI and Anthropic SDKs raise the errors of `httpx2`, which are not subclasses of the
    # `httpx` errors, so the classes are matched by name.
    return any(
        kind.__module__.split(".")[0] in _HTTP_LIBRARIES and kind.__name__ in _NEVER_SENT
        for kind in type(error).__mro__
    )


def _is_transient_without_status(cause: BaseException) -> bool:
    code = getattr(cause, "code", None)
    if isinstance(code, str) and code in TRANSIENT_RESPONSE_CODES:
        return True
    return isinstance(cause, _CONNECTION_ERRORS)


def _response_headers(cause: BaseException) -> Any:
    return getattr(getattr(cause, "response", None), "headers", None)


def _vetoed(cause: BaseException) -> bool:
    headers = _response_headers(cause)
    return headers is not None and str(headers.get("x-should-retry")).strip().lower() == "false"


def _delay_asked_for(cause: BaseException) -> float | None:
    headers = _response_headers(cause)
    if headers is None:
        return None
    try:
        in_milliseconds = headers.get("retry-after-ms")
        if in_milliseconds is not None:
            return max(float(in_milliseconds) / 1000, 0.0)
        after = headers.get("retry-after")
        if after is None:
            return None
        try:
            return max(float(after), 0.0)
        except ValueError:
            date = parsedate_to_datetime(after)
            return max(
                (date.replace(tzinfo=date.tzinfo or UTC) - datetime.now(UTC)).total_seconds(), 0.0
            )
    except (TypeError, ValueError):
        return None


class ModelRetry:
    """Tries a failed model call of one conversation again, as often as `waits` has entries, after
    waiting that long. It tells `calls` before each wait. The error of the last try is raised, and
    `calls` is told when the cost of a call that ended in an error is not known."""

    def __init__(
        self,
        calls: ModelCalls,
        conversation: str,
        waits: Sequence[float] = RETRY_WAITS,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._calls = calls
        self._conversation = conversation
        self._waits = tuple(waits)
        self._sleep = sleep

    def run[T](self, source: CallSource, call: Callable[[], T]) -> T:
        try:
            return self._run(source, call)
        except Exception as error:
            if may_have_been_billed(error):
                self._calls.cost_unknown(self._conversation)
            raise

    def _run[T](self, source: CallSource, call: Callable[[], T]) -> T:
        longest = max(self._waits, default=0.0)
        for attempt, wait in enumerate(self._waits, 1):
            try:
                return call()
            except Exception as error:
                floor = wait_at_least(error, longest)
                if floor is None:
                    raise
                pause = max(wait, floor)
                notice = RetryNotice(
                    source, error, attempt, len(self._waits), pause, may_have_been_billed(error)
                )
                self._calls.retrying(self._conversation, notice)
                self._sleep(pause)
        return call()
