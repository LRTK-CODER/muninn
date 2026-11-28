import threading
import time

import pytest

from muninn.core.errors import BudgetReachedError, UsageLimitError
from muninn.flow.together import Together


def test_ids_count_up_from_one_and_leave_out_the_ids_the_run_used() -> None:
    together = Together(lambda: frozenset({"hunter-1", "hunter-3"}), 4)

    assert together.ids("hunter", 3) == ["hunter-2", "hunter-4", "hunter-5"]


def test_ids_that_one_call_took_are_not_given_to_the_next_call() -> None:
    together = Together(frozenset, 4)

    assert together.ids("hunter", 2) == ["hunter-1", "hunter-2"]
    assert together.ids("hunter", 2) == ["hunter-3", "hunter-4"]
    assert together.ids("verifier", 1) == ["verifier-1"]


def test_run_returns_the_results_in_the_order_of_the_jobs() -> None:
    together = Together(frozenset, 3)

    def slow_first(job: int) -> int:
        time.sleep(0.05 if job == 0 else 0)
        return job * 10

    assert together.run([0, 1, 2, 3], slow_first) == [0, 10, 20, 30]


def test_run_runs_the_jobs_at_the_same_time_and_never_more_than_the_limit() -> None:
    together = Together(frozenset, 2)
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
    together = Together(frozenset, 4)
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
    together = Together(frozenset, 2)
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
