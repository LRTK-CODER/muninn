import threading

from muninn.core.results import HuntingLimit
from muninn.flow.hunting import HUNTING_TIME_OVER, HuntingTime


class Clock:
    def __init__(self) -> None:
        self.seconds = 1000.0

    def __call__(self) -> float:
        return self.seconds

    def pass_minutes(self, minutes: float) -> None:
        self.seconds += minutes * 60


def test_the_time_is_open_until_the_limit_and_over_from_it() -> None:
    clock = Clock()
    hunting = HuntingTime(10, clock)

    assert not hunting.over()
    clock.pass_minutes(9.99)
    assert not hunting.over()
    clock.pass_minutes(0.01)
    assert hunting.over()


def test_the_time_counts_from_the_moment_the_object_is_made() -> None:
    clock = Clock()
    clock.pass_minutes(500)
    hunting = HuntingTime(1.5, clock)

    clock.pass_minutes(1.4)

    assert not hunting.over()
    clock.pass_minutes(0.1)
    assert hunting.over()


def test_once_the_time_is_over_it_stays_over_even_if_the_clock_goes_back() -> None:
    clock = Clock()
    hunting = HuntingTime(10, clock)
    clock.pass_minutes(11)
    assert hunting.over()

    clock.pass_minutes(-30)

    assert hunting.over()
    assert hunting.minutes_left() == 0


def test_the_minutes_left_fall_to_zero_and_the_line_says_them() -> None:
    clock = Clock()
    hunting = HuntingTime(10, clock)
    clock.pass_minutes(2.5)

    assert hunting.minutes_left() == 7.5
    assert "7.5 minutes" in hunting.left_line()
    assert "10" in hunting.left_line()
    clock.pass_minutes(20)
    assert hunting.minutes_left() == 0
    assert "is over" in hunting.over_line()
    assert HUNTING_TIME_OVER in hunting.over_line()


def test_an_agent_that_starts_after_the_limit_is_remembered_and_one_before_is_not() -> None:
    clock = Clock()
    hunting = HuntingTime(10, clock)
    hunting.note_start("hunter-1")
    clock.pass_minutes(10)
    hunting.note_start("hunter-2")

    assert not hunting.started_late("hunter-1")
    assert hunting.started_late("hunter-2")
    assert not hunting.started_late("hunter-3")


def test_the_result_holds_the_limit_whether_it_was_reached_and_the_counts() -> None:
    clock = Clock()
    hunting = HuntingTime(10, clock)

    assert hunting.result(deferred_units=0) == HuntingLimit(
        minutes=10, reached=False, deferred_units=0, refused_hunters=0
    )

    clock.pass_minutes(12)
    hunting.add_deferred(3)
    hunting.add_deferred(2)
    hunting.refuse_hunter()
    hunting.refuse_hunter()

    assert hunting.over()
    assert hunting.result(deferred_units=7) == HuntingLimit(
        minutes=10, reached=True, deferred_units=7, refused_hunters=2
    )
    assert hunting.deferred_units == 5


def test_the_result_says_reached_when_the_clock_passed_the_limit_with_no_question_asked() -> None:
    clock = Clock()
    hunting = HuntingTime(1, clock)
    clock.pass_minutes(5)

    assert hunting.result(deferred_units=0).reached


def test_threads_that_count_together_lose_no_count() -> None:
    hunting = HuntingTime(10, Clock())

    def count() -> None:
        for _ in range(500):
            hunting.refuse_hunter()
            hunting.add_deferred(1)

    threads = [threading.Thread(target=count) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert (hunting.result(deferred_units=0).refused_hunters, hunting.deferred_units) == (
        4000,
        4000,
    )
