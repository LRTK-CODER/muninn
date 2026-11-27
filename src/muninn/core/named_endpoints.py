import re

from muninn.core.results import endpoint_key

_NAME = r"(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)"
_METHODS = rf"\b{_NAME}\b(?:\s*[,/]\s*\b{_NAME}\b)*"
_COUNTED = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
_PATH = r"/(?:\{[^{}\s`|]*\}|[^\s`|\"',;)\]}])*"
_BETWEEN = r"(?:[\s`*|:\-]|path\b)*"
_PAIR = re.compile(rf"({_METHODS}){_BETWEEN}(?<=[\s`*|:\-])({_PATH})")
_METHODS_CELL = re.compile(_METHODS)
_PATH_CELL = re.compile(_PATH)
_NAMES = re.compile(_NAME)
_CELL_MARKS = " \t`*"


def count_named_endpoints(text: str) -> int:
    """The number of distinct endpoints a text names as an HTTP method and a path.

    A pair is named in one of three forms: a method and a path on one line, a method line and a
    path line in a list, or a method cell and a path cell in one table row, in either column
    order. Several methods may share one path. HEAD and OPTIONS are not counted, and a URL with a
    scheme holds no path. Two names are the same endpoint when `endpoint_key` says so.
    """
    prose: list[str] = []
    named: list[tuple[str, str]] = []
    for line in text.splitlines():
        if line.lstrip().startswith("|"):
            named += _row_pairs(line)
        else:
            prose.append(line)
    named += _pairs("\n".join(prose))
    return len({endpoint_key(method, path.rstrip(".:*/") or "/") for method, path in named})


def _pairs(text: str) -> list[tuple[str, str]]:
    return [
        (method, path)
        for methods, path in _PAIR.findall(text)
        for method in _counted(methods)
    ]


def _row_pairs(row: str) -> list[tuple[str, str]]:
    methods: list[str] = []
    paths: list[str] = []
    named: list[tuple[str, str]] = []
    for cell in row.split("|"):
        bare = cell.strip(_CELL_MARKS)
        if _METHODS_CELL.fullmatch(bare):
            methods += _counted(bare)
        elif _PATH_CELL.fullmatch(bare):
            paths.append(bare)
        else:
            named += _pairs(cell)
    if paths:
        named += [(method, paths[0]) for method in methods]
    return named


def _counted(methods: str) -> list[str]:
    return [name for name in _NAMES.findall(methods) if name in _COUNTED]
