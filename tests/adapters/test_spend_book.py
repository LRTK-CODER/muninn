import math
import subprocess
import sys
import threading
from contextlib import ExitStack
from pathlib import Path

import pytest

from muninn.adapters.spend_book import LocalSpendBook
from muninn.core.models import Billing
from muninn.core.spend import Payer, ProviderSpend

RUN = "20261127-051219-0350"
OTHER_RUN = "20261127-061219-0351"


def payer(provider: str = "openai", run_id: str = RUN, node_id: str = "auth") -> Payer:
    return Payer(provider, Billing.API, run_id, node_id)


@pytest.fixture
def book(muninn_home: Path) -> LocalSpendBook:
    return LocalSpendBook(muninn_home)


def test_an_empty_book_has_no_cap_and_nothing_spent(book: LocalSpendBook) -> None:
    assert book.cap("openai") is None
    assert book.spent("openai") == 0.0
    assert book.providers() == {}
    assert book.run_spent(RUN) == 0.0


def test_the_book_lives_in_the_muninn_home(muninn_home: Path, book: LocalSpendBook) -> None:
    book.add(payer(), 0.5)

    assert (muninn_home / "spend.db").is_file()
    assert LocalSpendBook(muninn_home).spent("openai") == 0.5


def test_lines_add_up_by_provider_and_by_run(book: LocalSpendBook) -> None:
    book.add(payer(), 0.25)
    book.add(payer(node_id="report"), 0.5)
    book.add(payer(run_id=OTHER_RUN), 1.0)
    book.add(payer("anthropic"), 2.0)

    assert book.spent("openai") == 1.75
    assert book.spent("anthropic") == 2.0
    assert book.run_spent(RUN) == 2.75
    assert book.run_spent(OTHER_RUN) == 1.0


def test_a_line_with_no_amount_is_counted_but_not_added(book: LocalSpendBook) -> None:
    book.add(payer(), 0.25)
    book.add(payer(), None)
    book.add(payer(), None)

    assert book.spent("openai") == 0.25
    assert book.providers() == {"openai": ProviderSpend(None, 0.25, 2)}


def test_a_cap_is_set_replaced_and_removed(book: LocalSpendBook) -> None:
    book.set_cap("openai", 30.0)
    book.set_cap("openai", 12.5)

    assert book.cap("openai") == 12.5
    assert book.providers() == {"openai": ProviderSpend(12.5, 0.0, 0)}

    book.set_cap("openai", None)

    assert book.cap("openai") is None
    assert book.providers() == {}


def test_money_spent_outside_the_book_counts_toward_the_provider_and_no_run(
    book: LocalSpendBook,
) -> None:
    book.add_outside("openai", 16.32, "spent before the book existed")

    assert book.spent("openai") == 16.32
    assert book.run_spent(RUN) == 0.0


def test_two_threads_that_add_at_once_lose_no_line(book: LocalSpendBook) -> None:
    lines = 200

    def add_many(node_id: str) -> None:
        for _ in range(lines):
            book.add(payer(node_id=node_id), 0.01)
            book.add(payer(node_id=node_id), None)

    threads = [threading.Thread(target=add_many, args=(name,)) for name in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    spent = book.providers()["openai"]
    assert spent.unknown_replies == 2 * lines
    assert math.isclose(spent.spent_usd, 2 * lines * 0.01)


ADD_MANY = """
import sys
from pathlib import Path
from muninn.adapters.spend_book import LocalSpendBook
from muninn.core.models import Billing
from muninn.core.spend import Payer
book = LocalSpendBook(Path(sys.argv[1]))
payer = Payer("openai", Billing.API, sys.argv[2], "node")
print("ready", flush=True)
sys.stdin.readline()
for _ in range(int(sys.argv[3])):
    book.add(payer, 0.01)
    book.add(payer, None)
"""


def test_two_processes_that_add_at_once_lose_no_line(
    muninn_home: Path, book: LocalSpendBook
) -> None:
    lines = 200
    with ExitStack() as stack:
        processes = [
            stack.enter_context(
                subprocess.Popen(  # noqa: S603
                    [sys.executable, "-c", ADD_MANY, str(muninn_home), run_id, str(lines)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    text=True,
                )
            )
            for run_id in (RUN, OTHER_RUN)
        ]
        for process in processes:
            assert process.stdout is not None
            assert process.stdout.readline() == "ready\n"
        for process in processes:
            assert process.stdin is not None
            process.stdin.write("go\n")
            process.stdin.close()
        for process in processes:
            assert process.wait(timeout=120) == 0

    spent = book.providers()["openai"]
    assert spent.unknown_replies == 2 * lines
    assert math.isclose(spent.spent_usd, 2 * lines * 0.01)
    assert math.isclose(book.run_spent(RUN), lines * 0.01)
    assert math.isclose(book.run_spent(OTHER_RUN), lines * 0.01)
