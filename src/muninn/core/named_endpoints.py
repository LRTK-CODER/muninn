import re

from muninn.core.results import endpoint_key

_NAME = r"(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)"
_METHODS = rf"\b{_NAME}\b(?:[\s`*]*[,/][\s`*]*\b{_NAME}\b)*"
_COUNTED = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
_PATH = r"/(?:\{[^{}\s`|]*\}|[^\s`|\"',;)\]}])*"
_BETWEEN = r"(?:[\s`*|:\-]|(?i:path)\b)*"
_PAIR = re.compile(rf"({_METHODS}){_BETWEEN}(?<=[\s`*|:\-])({_PATH})")
_METHODS_CELL = re.compile(_METHODS)
_PATH_CELL = re.compile(_PATH)
_NAMES = re.compile(_NAME)
_CELL_MARKS = " \t`*"
_METHOD_HEADERS = frozenset({"method", "methods", "verb"})
_PATH_HEADERS = frozenset({"path", "route", "endpoint", "url"})


def named_endpoints(text: str) -> list[tuple[str, str]]:
    """The distinct endpoints a text names as an HTTP method and a path, as (method, path).

    Endpoints in table rows come first, then the others, each in the order of its first mention and
    spelled as there.

    A pair is named in one of three forms: a method and a path on one line, a method line and a
    path line in a list, or a method cell and a path cell in one table row, in either column
    order, with or without the outer pipes. Below a header row that names a method column and a
    path column, a row is read by those columns alone. Several methods may share one path. HEAD and
    OPTIONS are not counted, and a URL with a scheme holds no path. Two names are the same endpoint
    when `endpoint_key` says so.
    """
    prose: list[str] = []
    named: list[tuple[str, str]] = []
    columns: tuple[int, int] | None = None
    for line in text.splitlines():
        if "|" not in line:
            columns = None
            prose.append(line)
            continue
        cells = line.strip().removeprefix("|").removesuffix("|").split("|")
        if (header := _header_columns(cells)) is not None:
            columns = header
        elif columns is None:
            named += _row_pairs(cells)
        else:
            named += _column_pairs(cells, columns)
    named += _pairs("\n".join(prose))
    distinct: dict[tuple[str, str], tuple[str, str]] = {}
    for method, path in named:
        bare = path.rstrip(".:*/") or "/"
        distinct.setdefault(endpoint_key(method, bare), (method, bare))
    return list(distinct.values())


def _pairs(text: str) -> list[tuple[str, str]]:
    return [(method, path) for methods, path in _PAIR.findall(text) for method in _counted(methods)]


def _header_columns(cells: list[str]) -> tuple[int, int] | None:
    names = [cell.strip(_CELL_MARKS).lower() for cell in cells]
    method = next((n for n, name in enumerate(names) if name in _METHOD_HEADERS), None)
    path = next((n for n, name in enumerate(names) if name in _PATH_HEADERS), None)
    return None if method is None or path is None else (method, path)


def _column_pairs(cells: list[str], columns: tuple[int, int]) -> list[tuple[str, str]]:
    method, path = columns
    if max(method, path) >= len(cells):
        return []
    methods = cells[method].strip(_CELL_MARKS)
    found = _PATH_CELL.match(cells[path].strip(_CELL_MARKS))
    if found is None or not _METHODS_CELL.fullmatch(methods):
        return []
    return [(name, found.group()) for name in _counted(methods)]


def _row_pairs(cells: list[str]) -> list[tuple[str, str]]:
    methods: list[str] = []
    paths: list[str] = []
    named: list[tuple[str, str]] = []
    for cell in cells:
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
