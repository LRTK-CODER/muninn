import threading
import time

import pytest

from muninn.core.errors import BudgetReachedError, UsageLimitError
from muninn.flow.together import Line, Together


def test_run_returns_the_results_in_the_order_of_the_jobs() -> None:
    together = Together(3)

    def slow_first(job: int) -> int:
        time.sleep(0.05 if job == 0 else 0)
        return job * 10

    assert together.run([0, 1, 2, 3], slow_first) == [0, 10, 20, 30]


def test_run_runs_the_jobs_at_the_same_time_and_never_more_than_the_limit() -> None:
    together = Together(2)
    lock = threading.Lock()
    running = [0]
    peak = [0]
    pair = threading.Barrier(2, timeout=5)

    def work(job: int) -> int:
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        if job < 2:
            pair.wait()
        time.sleep(0.02)
        with lock:
            running[0] -= 1
        return job

    together.run([0, 1, 2, 3, 4], work)

    assert peak[0] == 2


@pytest.mark.parametrize("error", [BudgetReachedError("budget"), UsageLimitError("limit", None)])
def test_an_error_lets_the_other_jobs_finish_and_is_raised_afterwards(error: Exception) -> None:
    together = Together(4)
    finished: list[int] = []

    def work(job: int) -> int:
        if job == 1:
            raise error
        time.sleep(0.05)
        finished.append(job)
        return job

    with pytest.raises(type(error)) as raised:
        together.run([0, 1, 2], work)

    assert raised.value is error
    assert sorted(finished) == [0, 2]


def test_the_first_error_that_happened_is_the_one_raised() -> None:
    together = Together(2)
    first_raised = threading.Event()

    def work(job: int) -> int:
        if job == 0:
            first_raised.set()
            raise BudgetReachedError("first")
        first_raised.wait(5)
        time.sleep(0.05)
        raise UsageLimitError("second", None)

    with pytest.raises(BudgetReachedError):
        together.run([0, 1], work)


def test_a_line_gives_its_jobs_in_order_with_their_places_and_then_nothing() -> None:
    line = Line(["a", "b", "c"], lambda: True)

    assert [line.take(), line.take(), line.take()] == [(0, "a"), (1, "b"), (2, "c")]
    assert line.take() is None
    assert line.never_taken() == []


def test_a_line_asks_once_for_each_job_it_gives_and_not_again_once_all_are_taken() -> None:
    asked = [0]

    def may_start() -> bool:
        asked[0] += 1
        return True

    line = Line([1, 2, 3], may_start)
    for _ in range(3):
        assert line.take() is not None
    assert line.take() is None
    assert line.take() is None

    assert asked[0] == 3


def test_a_line_is_closed_for_good_at_the_first_no_and_never_asked_again() -> None:
    answers = iter([True, True, False, True, True])
    asked = [0]

    def may_start() -> bool:
        asked[0] += 1
        return next(answers)

    line = Line(list("abcde"), may_start)

    assert [line.take(), line.take()] == [(0, "a"), (1, "b")]
    assert line.take() is None
    assert line.take() is None
    assert line.take() is None
    assert asked[0] == 3
    assert line.never_taken() == [(2, "c"), (3, "d"), (4, "e")]


def test_a_line_that_says_no_at_once_takes_nothing() -> None:
    line = Line(["a", "b"], lambda: False)

    assert line.take() is None
    assert line.never_taken() == [(0, "a"), (1, "b")]


def test_a_line_asks_for_one_job_at_a_time_even_when_many_workers_take_at_once() -> None:
    inside = [0]
    overlapped = threading.Event()
    lock = threading.Lock()

    def may_start() -> bool:
        with lock:
            inside[0] += 1
            if inside[0] > 1:
                overlapped.set()
        time.sleep(0.002)
        with lock:
            inside[0] -= 1
        return True

    line = Line(list(range(30)), may_start)
    taken: list[int] = []

    def worker() -> None:
        while (job := line.take()) is not None:
            taken.append(job[0])

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert not overlapped.is_set()
    assert sorted(taken) == list(range(30))


def test_several_workers_that_take_at_once_still_get_a_prefix_of_the_jobs() -> None:
    asked = [0]
    lock = threading.Lock()

    def may_start() -> bool:
        with lock:
            asked[0] += 1
            return asked[0] <= 12

    line = Line(list(range(40)), may_start)
    taken: list[int] = []

    def worker() -> None:
        while (job := line.take()) is not None:
            time.sleep(0.001)
            with lock:
                taken.append(job[0])

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert sorted(taken) == list(range(12))
    assert [index for index, _ in line.never_taken()] == list(range(12, 40))
    assert asked[0] == 13
