from langchain_core.exceptions import ContextOverflowError

from muninn.core.errors import ModelCallError, UsageLimitError

GATEWAY_TIMEOUT = 504
_NEVER_SENT = frozenset(
    {"ConnectError", "ConnectTimeout", "PoolTimeout", "ProxyError", "UnsupportedProtocol"}
)
_HTTP_LIBRARIES = frozenset({"httpx", "httpx2"})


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
