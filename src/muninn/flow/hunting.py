import re
import threading
import time
from collections.abc import Callable

from muninn.core.ledger import Unit
from muninn.core.replies import planned_again
from muninn.core.results import HuntingLimit, plural

HUNTING_TIME_OVER = "hunting_time_over"
HUNTER_DECLINED = "hunter_declined"
VERIFIER_DECLINED = "verifier_declined"
DECLINED_HUNTER = "the API declined the call of this hunter"
SECONDS_PER_MINUTE = 60
_BLANKS = re.compile(r"[\s\ufeff]+")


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
            f"{plural(self.deferred_units, 'unit')} with the reason {HUNTING_TIME_OVER} and "
            "starts no hunter"
        )

    def refusal(self) -> str:
        """The reply to a spawn_subagent call that gives units after the limit."""
        return (
            f"error: no sub-agent started: the hunting time of {_minutes_text(self.minutes)} "
            f"minutes is over, so muninn starts no hunter. muninn deferred "
            f"{plural(self.deferred_units, 'unit')} with the reason {HUNTING_TIME_OVER}. Start no "
            "other hunter and no other coverage critic. Go on to the skill's Phase 3, and state "
            "in REPORT.md that a time limit ended the pass and which units are deferred."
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

    def result(self, deferred_units: int) -> HuntingLimit:
        """What the limit did. `deferred_units` is the number of units the ledger defers for the
        limit at the end, whoever deferred them: muninn or the main agent."""
        with self._lock:
            return HuntingLimit(
                minutes=self.minutes,
                reached=self._is_over(),
                deferred_units=deferred_units,
                refused_hunters=self._refused,
            )

    def _is_over(self) -> bool:
        if not self._over:
            self._over = self._clock() - self._start >= self.minutes * SECONDS_PER_MINUTE
        return self._over


def _minutes_text(minutes: float) -> str:
    return f"{minutes:g}"


def status_after_the_limit(
    status: str, reason: str | None, limit: HuntingLimit | None
) -> tuple[str, str | None]:
    """The status and the reason an audit ends with. A `complete` audit whose hunting time was
    reached and that has a unit deferred for it ends as incomplete with the limit's reason, and
    every other state is kept."""
    if status == "complete" and limit is not None and limit.reached and limit.deferred_units > 0:
        return "incomplete", HUNTING_TIME_OVER
    return status, reason


def status_after_a_decline(
    status: str, reason: str | None, declined_units: int, declined_candidates: int = 0
) -> tuple[str, str | None]:
    """The status and the reason an audit ends with once the hunting time has had its say. A
    `complete` audit with a unit deferred for a declined hunter ends as incomplete with
    `hunter_declined`. When it has none, one with a candidate whose verifier the API declined and
    that still has no record ends as incomplete with `verifier_declined`. Every other state is
    kept."""
    if status == "complete" and declined_units > 0:
        return "incomplete", HUNTER_DECLINED
    if status == "complete" and declined_candidates > 0:
        return "incomplete", VERIFIER_DECLINED
    return status, reason


def status_after_the_critic(
    status: str, reason: str | None, reason_when_named: str, *, critic_unsent: bool
) -> tuple[str, str | None]:
    """The status and the reason an audit ends with once the hunting time and the declines have
    had their say. A `complete` audit whose final coverage critic's last reply named missing units
    or units to reassign, and that muninn did not send back because the hunting time was over,
    ends as incomplete with `reason_when_named`. A missing unit that repeats a gap the main agent
    declined is not named. Every other state is kept."""
    if status == "complete" and critic_unsent:
        return "incomplete", reason_when_named
    return status, reason


def declined_hunter_reason(explanation: str) -> str:
    """The reason for a unit deferred because its hunter was declined: the fixed words and the
    explanation, without what cannot be written as UTF-8 and with each run of blanks one space and
    none at either end, which the ledger validator requires of a reason. An empty explanation
    leaves the fixed words alone."""
    writable = explanation.encode("utf-8", errors="ignore").decode("utf-8")
    words = _BLANKS.sub(" ", writable).strip(" ")
    return f"{DECLINED_HUNTER}: {words}" if words else DECLINED_HUNTER


def deferred_for(unit: Unit, reason: str) -> Unit:
    """The unit deferred with one reason: no owner, no evidence, and the reason."""
    deferred = planned_again(unit)
    deferred["status"] = "deferred"
    deferred["unresolved"] = [reason]
    return deferred


def deferred_by_the_limit(unit: Unit) -> Unit:
    """The unit deferred because the hunting time is over: no owner, no evidence, and the reason."""
    return deferred_for(unit, HUNTING_TIME_OVER)


def is_deferred_for_the_limit(unit: Unit) -> bool:
    """Whether the unit is deferred with a reason that begins with the limit's: muninn writes the
    reason alone, and a main agent that defers a unit itself may add words after it."""
    return unit.get("status") == "deferred" and any(
        isinstance(reason, str) and reason.startswith(HUNTING_TIME_OVER)
        for reason in unit.get("unresolved") or []
    )


HUNTING_NOTICE = """

This audit has a hunting time of {minutes} minutes, counted from the start of the audit. \
ledger_overview and the summary of a hunter say how much of it is left. When it is over, muninn \
does this itself:
- {refuses}. A hunter that is running ends as before.
- muninn defers every planned unit with the reason {reason} each time it handles a ledger tool \
call, and a unit that add_units adds later is deferred at once. After you stop, it defers a unit \
that is in_progress too.
- reassign_unit is refused.{apply_reply}
- muninn does not run its final coverage critic. It still sends back the other open work.
The result of the audit says that the limit was reached and how many units are deferred for it. \
An audit with a unit deferred for it ends as incomplete: when run-metadata.json says complete, \
muninn sets its run_status to incomplete and its incomplete_reason to {reason}."""


_APPLY_REPLY_AFTER_THE_TIME = (
    " apply_reply refuses a hunter's reply from a sub-agent that started after the time was over, "
    "and still applies the reply of a sub-agent that started before it and the replies of "
    "verifiers."
)
_APPLY_REPLY_VERIFIERS = " apply_reply still applies the replies of verifiers."


def hunting_notice(minutes: float, *, hunters: str = "agent") -> str:
    """The part of the main agent's instructions that says what muninn does at the limit. With
    `hunters` muninn, the hunters start through hunt_units, so that is the tool that refuses."""
    refuses = (
        "hunt_units starts no hunter"
        if hunters == "muninn"
        else "spawn_subagent refuses a call that gives units"
    )
    return HUNTING_NOTICE.format(
        minutes=_minutes_text(minutes),
        reason=HUNTING_TIME_OVER,
        refuses=refuses,
        apply_reply=_APPLY_REPLY_VERIFIERS if hunters == "muninn" else _APPLY_REPLY_AFTER_THE_TIME,
    )
