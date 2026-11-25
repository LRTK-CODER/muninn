import sys
import sysconfig
import tracemalloc
from collections.abc import Callable

import pytest

import traced_memory
from traced_memory import REBUILD_BLOCK, SEARCH_LIMIT, make_room_for_interned_strings, peak_of

INTERNED_IN_THE_CALL = 50
INTERNED_BEFORE_THE_REBUILD = 10
SMALL_SEARCH_LIMIT = 1_000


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


def test_a_call_measured_by_the_helper_does_not_meet_a_rebuild_of_the_interned_strings() -> None:
    place_a_rebuild_inside_the_next_call()
    tracemalloc.start()
    try:
        intern_throwaway(INTERNED_IN_THE_CALL)
        control = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    if control <= REBUILD_BLOCK:
        pytest.skip(
            "this interpreter did not rebuild its table of interned strings where the test "
            f"placed it: a plain measurement saw {control:,} bytes"
        )

    place_a_rebuild_inside_the_next_call()
    peak, _ = peak_of(lambda: intern_throwaway(INTERNED_IN_THE_CALL))

    assert peak < REBUILD_BLOCK


def test_the_helper_still_measures_when_no_rebuild_shows_and_does_not_search_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if sysconfig.get_config_var("Py_GIL_DISABLED"):
        pytest.skip("a free-threaded build never searches for a rebuild")
    if strings_until_rebuild() is None:
        pytest.skip("no rebuild of the interned-string table showed")
    monkeypatch.setattr(traced_memory, "SEARCH_LIMIT", SMALL_SEARCH_LIMIT)
    monkeypatch.setattr(traced_memory, "_search", traced_memory._Search())
    interned: list[str] = []
    real_intern: Callable[[str], str] = sys.intern

    def counting_intern(text: str) -> str:
        interned.append(text)
        return real_intern(text)

    monkeypatch.setattr(sys, "intern", counting_intern)

    searched = make_room_for_interned_strings()
    searches = len(interned)
    searched_again = make_room_for_interned_strings()
    peak, result = peak_of(lambda: "result")

    assert not searched
    assert searches == SMALL_SEARCH_LIMIT
    assert not searched_again
    assert len(interned) == searches
    assert result == "result"
    assert peak < REBUILD_BLOCK
