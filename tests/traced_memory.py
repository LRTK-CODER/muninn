import sys
import sysconfig
import tracemalloc
from collections.abc import Callable
from dataclasses import dataclass

REBUILD_BLOCK = 100_000
SEARCH_LIMIT = 3_000_000
CHECK_EVERY = 256


@dataclass
class _Search:
    gave_up: bool = False


_search = _Search()


def make_room_for_interned_strings() -> bool:
    """Make the interpreter rebuild its table of interned strings now.

    ``tracemalloc`` counts the block of a rebuilt table in whatever is being measured at the
    time, and ``pathlib`` interns every path part, so where a rebuild lands depends on what ran
    before. After a rebuild the table has room for far more strings than a measured call
    interns. Returns False when no rebuild showed, and then never searches again; on a
    free-threaded build it does not search, because interned strings are never freed there.
    """
    if sysconfig.get_config_var("Py_GIL_DISABLED") or _search.gave_up:
        return False
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        for number in range(1, SEARCH_LIMIT + 1):
            sys.intern(f"room-{number}")
            if number % CHECK_EVERY == 0:
                now = tracemalloc.get_traced_memory()[0]
                if now - before > REBUILD_BLOCK:
                    return True
                before = now
    finally:
        tracemalloc.stop()
    _search.gave_up = True
    return False


def peak_of[T](call: Callable[[], T]) -> tuple[int, T]:
    """Peak memory of ``call`` and its result, measured once under ``tracemalloc``."""
    return _measured(call, lambda before: tracemalloc.get_traced_memory()[1])


def kept_by[T](call: Callable[[], T]) -> tuple[int, T]:
    """Memory still held after ``call`` and its result, measured while the result is alive."""
    return _measured(call, lambda before: tracemalloc.get_traced_memory()[0] - before)


def _measured[T](call: Callable[[], T], read: Callable[[int], int]) -> tuple[int, T]:
    make_room_for_interned_strings()
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        result = call()
        return read(before), result
    finally:
        tracemalloc.stop()
