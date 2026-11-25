import tracemalloc
from collections.abc import Callable


def lowest_peak[T](call: Callable[[], T]) -> tuple[int, T]:
    """Measure the peak memory of ``call`` once under ``tracemalloc``.

    The interpreter rebuilds its table of interned strings in one block when it runs out of
    room, and ``tracemalloc`` counts that block in whichever call is measured at the time.
    """
    tracemalloc.start()
    try:
        result = call()
        return tracemalloc.get_traced_memory()[1], result
    finally:
        tracemalloc.stop()
