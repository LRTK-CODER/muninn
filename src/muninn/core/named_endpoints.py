import re

from muninn.core.results import endpoint_key

_PAIR = re.compile(
    r"\b(GET|POST|PUT|PATCH|DELETE)\b([^/]{0,40}?)(?<=[\s`|(\"'])(/[A-Za-z0-9_\-{}<>:.*/]*)"
)


def count_named_endpoints(text: str) -> int:
    """The number of distinct endpoints a text names as an HTTP method and a path.

    The method and the path may sit on one line, on two lines of a list, or in a table row. HEAD
    and OPTIONS are not counted, and a URL with a scheme holds no path. Two names are the same
    endpoint when `endpoint_key` says so.
    """
    return len(
        {
            endpoint_key(method, path.rstrip(".:*/") or "/")
            for method, _, path in _PAIR.findall(text)
        }
    )
