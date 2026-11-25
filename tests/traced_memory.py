import tracemalloc
from collections.abc import Callable


def lowest_peak[T](call: Callable[[], T]) -> tuple[int, T]:
    """Peak memory of ``call``, the lowest of two measurements, and its result.

    The interpreter rebuilds its table of interned strings in one block when it runs out of
    room, and ``tracemalloc`` counts that block in whichever call is measured at the time. The
    table then has room for thousands of strings, so one rebuild cannot land in two measurements
    in a row. Build everything the call needs inside it, so nothing carries over.
    """
    return _lowest_of_two(call, lambda before: tracemalloc.get_traced_memory()[1])


def lowest_kept[T](call: Callable[[], T]) -> tuple[int, T]:
    """Memory still held after ``call``, the lowest of two measurements, and its result.

    The result is still alive when the memory is read, so return what should be held. See
    ``lowest_peak`` for why there are two.
    """
    return _lowest_of_two(call, lambda before: tracemalloc.get_traced_memory()[0] - before)


def _lowest_of_two[T](call: Callable[[], T], read: Callable[[int], int]) -> tuple[int, T]:
    first = _measured(call, read)
    second = _measured(call, read)
    return second if second[0] < first[0] else first


def _measured[T](call: Callable[[], T], read: Callable[[int], int]) -> tuple[int, T]:
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        result = call()
        return read(before), result
    finally:
        tracemalloc.stop()
