from collections.abc import Container, Sequence

from rich.console import Console
from rich.table import Table

UNBOUNDED = 10_000


def _table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    columns: Sequence[int],
    *,
    numbered: bool = False,
    unbreakable: Container[int] = (),
) -> Table:
    table = Table(title_justify="left")
    if numbered:
        table.add_column("#", justify="right", no_wrap=True)
    for column in columns:
        table.add_column(headers[column], overflow="fold", no_wrap=column in unbreakable)
    for number, row in enumerate(rows, 1):
        cells = [row[i] for i in columns]
        table.add_row(*([str(number), *cells] if numbered else cells))
    return table


def split_columns(
    headers: Sequence[str], rows: Sequence[Sequence[str]], keys: Sequence[int], width: int
) -> list[list[int]] | None:
    console = Console(width=width)
    options = console.options.update_width(UNBOUNDED)

    def fits(columns: list[int], *, numbered: bool) -> bool:
        table = _table(headers, rows, columns, numbered=numbered)
        return console.measure(table, options=options).maximum <= width

    everything = list(range(len(headers)))
    if fits(everything, numbered=False):
        return None
    parts = [list(keys)]
    current: list[int] = []
    for column in everything:
        if column in keys:
            continue
        if current and not fits([*current, column], numbered=True):
            parts.append(current)
            current = []
        current.append(column)
    return [*parts, current] if current else parts


def print_history(
    console: Console,
    title: str,
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    keys: Sequence[str],
) -> None:
    key_columns = [headers.index(name) for name in keys]
    parts = split_columns(headers, rows, key_columns, console.width)
    if parts is None:
        table = _table(headers, rows, range(len(headers)))
        table.title = title
        console.print(table)
        return
    for number, columns in enumerate(parts):
        table = _table(
            headers,
            rows,
            columns,
            numbered=True,
            unbreakable=key_columns[1:] if number == 0 else (),
        )
        table.title = title if number == 0 else f"{title} (continued)"
        console.print(table)
