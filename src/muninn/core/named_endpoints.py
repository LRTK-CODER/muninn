import re

from muninn.core.results import endpoint_key

_METHOD = r"(?:GET|POST|PUT|PATCH|DELETE)"
_PATH = r"/[A-Za-z0-9_\-{}<>:.*/]*"
_BETWEEN = r"(?:[\s`*|:\-]|path\b)*"
_PAIR = re.compile(rf"\b({_METHOD})\b{_BETWEEN}(?<=[\s`*|:\-])({_PATH})")
_METHOD_CELL = re.compile(_METHOD)
_PATH_CELL = re.compile(_PATH)
_CELL_MARKS = " \t`*"


def count_named_endpoints(text: str) -> int:
    """The number of distinct endpoints a text names as an HTTP method and a path.

    A pair is named in one of three forms: a method and a path on one line, a method line and a
    path line in a list, or a method cell and a path cell in one table row, in either column
    order. HEAD and OPTIONS are not counted, and a URL with a scheme holds no path. Two names are
    the same endpoint when `endpoint_key` says so.
    """
    rows = [line for line in text.splitlines() if line.lstrip().startswith("|")]
    prose = "\n".join(line for line in text.splitlines() if line not in rows)
    named = _pairs(prose)
    for row in rows:
        named += _row_pairs(row)
    return len({endpoint_key(method, path.rstrip(".:*/") or "/") for method, path in named})


def _pairs(text: str) -> list[tuple[str, str]]:
    return _PAIR.findall(text)


def _row_pairs(row: str) -> list[tuple[str, str]]:
    methods: list[str] = []
    paths: list[str] = []
    named: list[tuple[str, str]] = []
    for cell in row.split("|"):
        bare = cell.strip(_CELL_MARKS)
        if _METHOD_CELL.fullmatch(bare):
            methods.append(bare)
        elif _PATH_CELL.fullmatch(bare):
            paths.append(bare)
        else:
            named += _pairs(cell)
    if paths:
        named += [(method, paths[0]) for method in methods]
    return named
