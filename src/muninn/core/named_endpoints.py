import re

from muninn.core.results import endpoint_key

_METHOD = r"(?:GET|POST|PUT|PATCH|DELETE)"
_PATH = r"/[A-Za-z0-9_\-{}<>:.*/]*"
_BETWEEN = r"(?:[\s`*|:\-]|path\b)*"
_PAIR = re.compile(rf"\b({_METHOD})\b{_BETWEEN}(?<=[\s`*|:\-])({_PATH})")


def count_named_endpoints(text: str) -> int:
    """The number of distinct endpoints a text names as an HTTP method and a path.

    The method and the path may sit on one line, on two lines of a list, or in a table row. HEAD
    and OPTIONS are not counted, and a URL with a scheme holds no path. Two names are the same
    endpoint when `endpoint_key` says so.
    """
    return len(
        {endpoint_key(method, path.rstrip(".:*/") or "/") for method, path in _PAIR.findall(text)}
    )
