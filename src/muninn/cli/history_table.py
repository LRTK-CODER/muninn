from collections.abc import Sequence

from rich.console import Console
from rich.markup import escape
from rich.table import Table

UNBOUNDED = 10_000


def _table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    columns: Sequence[int],
    *,
    numbered: bool = False,
) -> Table:
    table = Table(title_justify="left")
    if numbered:
        table.add_column("#", justify="right", no_wrap=True)
    for column in columns:
        table.add_column(headers[column], overflow="fold")
    for number, row in enumerate(rows, 1):
        cells = [escape(row[i]) for i in columns]
        table.add_row(*([str(number), *cells] if numbered else cells))
    return table


def split_columns(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    keys: Sequence[int],
    width: int,
    *,
    first_key_alone: bool = False,
) -> list[list[int]] | None:
    """The columns of each piece, or None when the table fits. The key columns form the first piece.
    With `first_key_alone`, key columns that do not fit together give way from the last one."""
    console = Console(width=width)
    options = console.options.update_width(UNBOUNDED)

    def fits(columns: list[int], *, numbered: bool) -> bool:
        table = _table(headers, rows, columns, numbered=numbered)
        return console.measure(table, options=options).maximum <= width

    everything = list(range(len(headers)))
    if fits(everything, numbered=False):
        return None
    keys = list(keys)
    while first_key_alone and len(keys) > 1 and not fits(keys, numbered=True):
        keys.pop()
    parts = [keys]
    current: list[int] = []
    for column in everything:
        if column in keys:
            continue
        if current and not fits([*current, column], numbered=True):
            parts.append(current)
            current = []
        current.append(column)
    return [*parts, current] if current else parts


def print_history(  # noqa: PLR0913
    console: Console,
    title: str,
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    keys: Sequence[str],
    *,
    first_key_alone: bool = False,
) -> None:
    key_columns = [headers.index(name) for name in keys]
    parts = split_columns(
        headers, rows, key_columns, console.width, first_key_alone=first_key_alone
    )
    if parts is None:
        table = _table(headers, rows, range(len(headers)))
        table.title = title
        console.print(table)
        return
    for number, columns in enumerate(parts):
        console.print(title if number == 0 else f"{title} (continued)", style="table.title")
        console.print(_table(headers, rows, columns, numbered=True))
