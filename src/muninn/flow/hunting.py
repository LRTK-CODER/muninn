import threading
import time
from collections.abc import Callable

from muninn.core.ledger import Unit
from muninn.core.replies import planned_again
from muninn.core.results import HuntingLimit

HUNTING_TIME_OVER = "hunting_time_over"
SECONDS_PER_MINUTE = 60


class HuntingTime:
    """The clock of an audit node's hunting time and what the limit did.

    It is open until `minutes` have passed since it was made, then over, and it never goes back.
    Sub-agents run in threads, so one lock guards all of its state. The clock is a callable that
    gives seconds, `time.monotonic` unless a test moves its own.
    """

    def __init__(self, minutes: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.minutes = minutes
        self._clock = clock
        self._lock = threading.Lock()
        self._start = clock()
        self._over = False
        self._deferred = 0
        self._refused = 0
        self._late: set[str] = set()

    def over(self) -> bool:
        with self._lock:
            return self._is_over()

    def minutes_left(self) -> float:
        with self._lock:
            if self._is_over():
                return 0.0
            return self.minutes - (self._clock() - self._start) / SECONDS_PER_MINUTE

    def line(self) -> str:
        """The one line about the hunting time that muninn adds to its replies."""
        return self.over_line() if self.over() else self.left_line()

    def left_line(self) -> str:
        """The line that tells the main agent how much of the hunting time is left."""
        return (
            f"hunting time left: {self.minutes_left():.1f} minutes of {_minutes_text(self.minutes)}"
        )

    def over_line(self) -> str:
        """The line that tells the main agent the hunting time is over and what muninn did."""
        return (
            f"the hunting time of {_minutes_text(self.minutes)} minutes is over: muninn deferred "
            f"{self.deferred_units} units with the reason {HUNTING_TIME_OVER} and starts no hunter"
        )

    @property
    def deferred_units(self) -> int:
        with self._lock:
            return self._deferred

    def add_deferred(self, count: int) -> None:
        with self._lock:
            self._deferred += count

    def refuse_hunter(self) -> None:
        with self._lock:
            self._refused += 1

    def note_start(self, agent_id: str) -> None:
        """Remember that the sub-agent with this ID started, and whether it started after the
        limit."""
        with self._lock:
            if self._is_over():
                self._late.add(agent_id)

    def started_late(self, agent_id: str) -> bool:
        with self._lock:
            return agent_id in self._late

    def result(self) -> HuntingLimit:
        with self._lock:
            return HuntingLimit(
                minutes=self.minutes,
                reached=self._is_over(),
                deferred_units=self._deferred,
                refused_hunters=self._refused,
            )

    def _is_over(self) -> bool:
        if not self._over:
            self._over = self._clock() - self._start >= self.minutes * SECONDS_PER_MINUTE
        return self._over


def _minutes_text(minutes: float) -> str:
    return f"{minutes:g}"


def deferred_by_the_limit(unit: Unit) -> Unit:
    """The unit deferred because the hunting time is over: no owner, no evidence, and the reason."""
    deferred = planned_again(unit)
    deferred["status"] = "deferred"
    deferred["unresolved"] = [HUNTING_TIME_OVER]
    return deferred
