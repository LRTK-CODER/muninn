import sys
import tracemalloc

import pytest

from traced_memory import lowest_peak

REBUILD_BLOCK = 100_000
SEARCH_LIMIT = 3_000_000
INTERNED_IN_THE_CALL = 50
INTERNED_BEFORE_THE_REBUILD = 10


def strings_until_rebuild() -> int | None:
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        for number in range(1, SEARCH_LIMIT + 1):
            sys.intern(f"arrange-{number}")
            now = tracemalloc.get_traced_memory()[0]
            if now - before > REBUILD_BLOCK:
                return number
            before = now
        return None
    finally:
        tracemalloc.stop()


def intern_throwaway(count: int) -> None:
    for number in range(count):
        sys.intern(f"filler-{number}")


def place_a_rebuild_inside_the_next_call() -> None:
    first = strings_until_rebuild()
    room = strings_until_rebuild()
    if first is None or room is None:
        pytest.skip(
            f"no rebuild of the interned-string table showed within {SEARCH_LIMIT:,} strings; "
            "this interpreter may not behave the way the test arranges"
        )
    intern_throwaway(room - INTERNED_BEFORE_THE_REBUILD)


def test_one_measurement_of_a_call_that_meets_a_rebuild_of_the_interned_strings_sees_it() -> None:
    place_a_rebuild_inside_the_next_call()

    tracemalloc.start()
    try:
        intern_throwaway(INTERNED_IN_THE_CALL)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert peak > REBUILD_BLOCK


def test_the_lowest_of_two_measurements_does_not_see_a_rebuild_of_the_interned_strings() -> None:
    place_a_rebuild_inside_the_next_call()

    peak, _ = lowest_peak(lambda: intern_throwaway(INTERNED_IN_THE_CALL))

    assert peak < REBUILD_BLOCK
