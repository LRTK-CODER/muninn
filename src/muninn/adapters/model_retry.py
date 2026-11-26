import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

import anthropic
import httpx
import openai
from langchain_core.exceptions import ContextOverflowError

from muninn.core.errors import ModelCallError, UsageLimitError
from muninn.flow.ports import CallSource, ModelCalls, RetryNotice

RETRY_WAITS = (5.0, 10.0, 20.0, 40.0, 60.0)
RETRIED_STATUSES = frozenset({408, 409, 429})
FIRST_SERVER_ERROR = 500
QUOTA_USED_UP_CODE = "insufficient_quota"
_CONNECTION_ERRORS = (httpx.TransportError, openai.APIConnectionError, anthropic.APIConnectionError)


def wait_at_least(error: Exception, longest_wait: float) -> float | None:
    """How many seconds to wait before trying a failed call again, or None when waiting will not
    help.

    The adapters keep the provider's error as the cause of a `ModelCallError`, and that cause says
    whether the failure looks transient. A usage limit is waited out only when it resets within
    `longest_wait`.
    """
    if isinstance(error, UsageLimitError):
        if error.resets_at is None:
            return None
        remaining = (error.resets_at - datetime.now(UTC)).total_seconds()
        return max(remaining, 0.0) if remaining <= longest_wait else None
    if not isinstance(error, ModelCallError):
        return None
    cause = error.__cause__
    if isinstance(cause, ContextOverflowError):
        return None
    status = getattr(cause, "status_code", None)
    if status is None:
        return 0.0 if isinstance(cause, _CONNECTION_ERRORS) else None
    if getattr(cause, "code", None) == QUOTA_USED_UP_CODE:
        return None
    return 0.0 if status in RETRIED_STATUSES or status >= FIRST_SERVER_ERROR else None


class ModelRetry:
    """Tries a failed model call of one conversation again, as often as `waits` has entries, after
    waiting that long. It tells `calls` before each wait. The error of the last try is raised."""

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
        longest = max(self._waits, default=0.0)
        for attempt, wait in enumerate(self._waits, 1):
            try:
                return call()
            except Exception as error:
                floor = wait_at_least(error, longest)
                if floor is None:
                    raise
                pause = max(wait, floor)
                notice = RetryNotice(source, error, attempt, len(self._waits), pause)
                self._calls.retrying(self._conversation, notice)
                self._sleep(pause)
        return call()
