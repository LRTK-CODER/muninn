from collections.abc import Sequence

from rich.console import Console
from rich.table import Table

UNBOUNDED = 10_000


def _table(
    title: str, headers: Sequence[str], rows: Sequence[Sequence[str]], columns: Sequence[int]
) -> Table:
    table = Table(*(headers[i] for i in columns), title=title, title_justify="left")
    for column in table.columns:
        column.overflow = "fold"
    for row in rows:
        table.add_row(*(row[i] for i in columns))
    return table


def column_groups(
    headers: Sequence[str], rows: Sequence[Sequence[str]], keys: int, width: int
) -> list[list[int]]:
    console = Console(width=width)
    options = console.options.update_width(UNBOUNDED)

    def fits(columns: list[int]) -> bool:
        return console.measure(_table("", headers, rows, columns), options=options).maximum <= width

    groups: list[list[int]] = []
    current = list(range(keys))
    for column in range(keys, len(headers)):
        trial = [*current, column]
        if len(current) > keys and not fits(trial):
            groups.append(current)
            current = [*range(keys), column]
        else:
            current = trial
    return [*groups, current]


def print_history(
    console: Console,
    title: str,
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    keys: int,
) -> None:
    for number, columns in enumerate(column_groups(headers, rows, keys, console.width)):
        console.print(
            _table(title if number == 0 else f"{title} (continued)", headers, rows, columns)
        )
