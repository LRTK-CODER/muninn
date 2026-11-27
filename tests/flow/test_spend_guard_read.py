import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from muninn.adapters.spend_book import LocalSpendBook
from muninn.core.models import Billing
from muninn.core.spend import Payer
from muninn.flow.allowance import Allowance

PAYER = Payer("openai", Billing.API, "20261127-051219-0350", "auth")


def another_command_raises_the_cap_and_a_reply_is_counted(home: Path) -> None:
    other = LocalSpendBook(home)
    other.set_cap("openai", 100.0)
    other.add(PAYER, 1.5)


@pytest.fixture
def after_next_read(monkeypatch: pytest.MonkeyPatch) -> Callable[[Callable[[], None]], None]:
    """Arms a hook that runs once, right after the book closes the next connection it opened.

    Another command acts exactly when the guard has finished one read, with no waiting."""
    real_connect = sqlite3.connect
    pending: list[Callable[[], None]] = []

    class Connection(sqlite3.Connection):
        def close(self) -> None:
            super().close()
            if pending:
                pending.pop()()

    def connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection: sqlite3.Connection = real_connect(*args, **{**kwargs, "factory": Connection})
        return connection

    monkeypatch.setattr(sqlite3, "connect", connect)
    return pending.append


def test_the_guard_decides_from_the_cap_and_the_total_of_one_read(
    muninn_home: Path, after_next_read: Callable[[Callable[[], None]], None]
) -> None:
    book = LocalSpendBook(muninn_home)
    book.set_cap("openai", 1.0)
    guard = Allowance(book=book).paid_by(PAYER)

    after_next_read(lambda: another_command_raises_the_cap_and_a_reply_is_counted(muninn_home))
    guard.check()

    assert book.cap("openai") == 100.0
    assert book.spent("openai") == 1.5
    guard.check()


@pytest.fixture
def tables_read(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Names every table that a statement prepared from now on reads.

    SQLite asks its authorizer for each table a statement reads when the statement is prepared, so
    a table that no prepared statement names was not read."""
    real_connect = sqlite3.connect
    read: list[str] = []

    def record(action: int, table: str | None, *_: object) -> int:
        if action == sqlite3.SQLITE_READ and table is not None:
            read.append(table)
        return sqlite3.SQLITE_OK

    class Connection(sqlite3.Connection):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.set_authorizer(record)

    def connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection: sqlite3.Connection = real_connect(*args, **{**kwargs, "factory": Connection})
        return connection

    monkeypatch.setattr(sqlite3, "connect", connect)
    return read


def test_the_guard_does_not_add_up_the_lines_of_a_provider_with_no_cap(
    muninn_home: Path, tables_read: list[str]
) -> None:
    book = LocalSpendBook(muninn_home)
    book.add(PAYER, 1.5)
    guard = Allowance(book=book).paid_by(PAYER)
    tables_read.clear()

    guard.check()

    assert "caps" in tables_read, "the guard looks the cap up"
    assert "spend" not in tables_read, "the lines are not read when there is no cap"


def test_the_guard_adds_up_the_lines_of_a_provider_with_a_cap(
    muninn_home: Path, tables_read: list[str]
) -> None:
    book = LocalSpendBook(muninn_home)
    book.set_cap("openai", 100.0)
    book.add(PAYER, 1.5)
    guard = Allowance(book=book).paid_by(PAYER)
    tables_read.clear()

    guard.check()

    assert "spend" in tables_read, "with a cap the lines are what the cap is compared with"
