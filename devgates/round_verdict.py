import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime

from devgates.round_model import Verdict
from devgates.rule import Line, RoundRule


@dataclass(frozen=True, slots=True)
class ReaderOutput:
    """The JSON object on the last line of what the reader printed."""

    metrics: dict[str, float]
    per_app: dict[str, dict[str, float]]
    runs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Evidence:
    """What a verdict is decided from, besides the rule. The shell collects it."""

    integrity: tuple[str, ...]
    unfinished: tuple[str, ...]
    lost: tuple[str, ...]
    reader: ReaderOutput | str | None
    round_runs: frozenset[str]
    baseline_runs: frozenset[str]
    run_starts: Mapping[str, datetime | None]
    frozen_at: datetime
    failed: Mapping[str, int] = field(default_factory=dict)
    runless: tuple[str, ...] = ()
    required_runs: tuple[str, ...] = ()


NOT_FINITE = "The reader printed a number that is not finite (NaN, an infinity, or too large)."


class _NotFiniteError(ValueError):
    pass


def _refuse_constant(name: str) -> float:
    raise _NotFiniteError(name)


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _is_finite(value: int | float) -> bool:
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def parse_reader_output(stdout: str) -> ReaderOutput | str:
    """The last non-empty line must be one JSON object. A string is the reason it is not."""
    lines = [line for line in stdout.splitlines() if line.strip()]
    if not lines:
        return "The reader printed nothing, so there is no JSON object on its last line."
    try:
        data = json.loads(lines[-1], parse_constant=_refuse_constant)
    except _NotFiniteError:
        return NOT_FINITE
    except json.JSONDecodeError:
        return "The last line of the reader's output is not a JSON object."
    if not isinstance(data, dict):
        return "The last line of the reader's output is not a JSON object."
    metrics = data.get("metrics")
    per_app = data.get("per_app", {})
    runs = data.get("runs")
    if not isinstance(metrics, dict) or not all(_is_number(v) for v in metrics.values()):
        return "The reader's JSON has no 'metrics' object of numbers."
    if not isinstance(per_app, dict) or not all(
        isinstance(app, dict) and all(_is_number(v) for v in app.values())
        for app in per_app.values()
    ):
        return "The reader's 'per_app' is not an object of objects of numbers."
    if not isinstance(runs, list) or not all(isinstance(run, str) for run in runs):
        return "The reader's JSON has no 'runs' list of run ids."
    numbers = [*metrics.values(), *(value for app in per_app.values() for value in app.values())]
    if not all(_is_finite(value) for value in numbers):
        return NOT_FINITE
    return ReaderOutput(
        metrics={key: float(value) for key, value in metrics.items()},
        per_app={
            app: {key: float(value) for key, value in numbers.items()}
            for app, numbers in per_app.items()
        },
        runs=tuple(runs),
    )


def decide(rule: RoundRule, evidence: Evidence, now: datetime | None = None) -> Verdict:
    """Pure: the verdict of a round from its rule and its evidence."""
    decided_at = (now or datetime.now(UTC)).isoformat(timespec="seconds")
    reasons = _reasons_for_none(rule, evidence)
    reader = evidence.reader if isinstance(evidence.reader, ReaderOutput) else None
    metrics = reader.metrics if reader else {}
    per_app = reader.per_app if reader else {}
    if reasons or reader is None:
        return Verdict("none", tuple(reasons), metrics, per_app, decided_at)
    broken = _floors(rule, reader, on_the_line=False)
    if broken:
        return Verdict("fail", tuple(broken), metrics, per_app, decided_at)
    touching = _floors(rule, reader, on_the_line=True)
    if touching:
        return Verdict("none", tuple(touching), metrics, per_app, decided_at)
    passes = all(line.holds(reader.metrics[line.metric]) for line in rule.pass_lines)
    fails = bool(rule.fail_lines) and all(
        line.holds(reader.metrics[line.metric]) for line in rule.fail_lines
    )
    if passes and fails:
        return Verdict(
            "none",
            ("Every pass line and every fail line holds, so the rule contradicts itself.",),
            metrics,
            per_app,
            decided_at,
        )
    if passes:
        return Verdict("pass", _holding(rule.pass_lines, "pass"), metrics, per_app, decided_at)
    if fails:
        return Verdict("fail", _holding(rule.fail_lines, "fail"), metrics, per_app, decided_at)
    return Verdict(
        "none",
        ("No pass line set and no fail line set holds. A value on a line holds for neither.",),
        metrics,
        per_app,
        decided_at,
    )


def _holding(lines: tuple[Line, ...], kind: str) -> tuple[str, ...]:
    return tuple(f"{kind} line holds: {line.text()}" for line in lines)


def _reasons_for_none(rule: RoundRule, evidence: Evidence) -> list[str]:
    reasons = list(evidence.integrity)
    reasons += [f"Slot {slot} is not finished." for slot in evidence.unfinished]
    reasons += _missing_slots(rule, evidence)
    if not rule.pass_lines:
        reasons.append("The rule has no pass line, so the round decides nothing.")
    reader = evidence.reader
    if isinstance(reader, str):
        reasons.append(reader)
        return reasons
    if reader is None:
        return reasons
    reasons += _unused_runs(reader, evidence)
    reasons += _unknown_runs(reader, evidence)
    reasons += _early_runs(evidence)
    reasons += _missing_numbers(rule, reader)
    return reasons


def _missing_slots(rule: RoundRule, evidence: Evidence) -> list[str]:
    """A slot that was lost or exited with a code other than 0 is missing. A round may miss as
    many as the rule's may_fail allows, and no more."""
    missing = [
        f"Slot {slot} was lost: its process was gone and it is not run again."
        for slot in evidence.lost
    ]
    missing += [
        f"Slot {slot} exited with code {code}, so it is missing."
        for slot, code in evidence.failed.items()
    ]
    missing += [
        f"Slot {slot} exited with code 0 and left no run, so it is missing."
        for slot in evidence.runless
    ]
    if len(missing) <= rule.may_fail:
        return []
    return [
        *missing,
        f"{len(missing)} slots are missing, and runs.may_fail allows {rule.may_fail}.",
    ]


def _unused_runs(reader: ReaderOutput, evidence: Evidence) -> list[str]:
    return [
        f"The reader did not use run {run}, which belongs to a slot that is not missing."
        for run in evidence.required_runs
        if run not in reader.runs
    ]


def _unknown_runs(reader: ReaderOutput, evidence: Evidence) -> list[str]:
    allowed = evidence.round_runs | evidence.baseline_runs
    return [
        f"The reader used run {run}, which is neither a run of this round "
        "nor in the baseline_runs file."
        for run in reader.runs
        if run not in allowed
    ]


def _early_runs(evidence: Evidence) -> list[str]:
    reasons: list[str] = []
    for run in sorted(evidence.round_runs):
        started = evidence.run_starts.get(run)
        if started is None:
            reasons.append(f"Run {run} of this round has no start time in the run store.")
        elif started <= evidence.frozen_at:
            reasons.append(
                f"Run {run} started at {started.isoformat(timespec='seconds')}, "
                f"which is not later than the freeze at "
                f"{evidence.frozen_at.isoformat(timespec='seconds')}."
            )
    return reasons


def _missing_numbers(rule: RoundRule, reader: ReaderOutput) -> list[str]:
    reasons = [
        f"The reader did not print the metric {line.metric!r} that a {kind} line names."
        for kind, lines in (("pass", rule.pass_lines), ("fail", rule.fail_lines))
        for line in lines
        if line.metric not in reader.metrics
    ]
    if not rule.floors:
        return reasons
    apps = rule.apps if rule.apps is not None else tuple(reader.per_app)
    if not apps:
        reasons.append("The rule has floors, but the reader printed no per_app numbers.")
    for app in apps:
        numbers = reader.per_app.get(app)
        if numbers is None:
            reasons.append(f"The app {app!r} is missing from per_app while floors are set.")
            continue
        reasons += [
            f"The reader did not print the metric {line.metric!r} of the app {app!r} for a floor."
            for line in rule.floors
            if line.metric not in numbers
        ]
    return reasons


def _floors(rule: RoundRule, reader: ReaderOutput, *, on_the_line: bool) -> list[str]:
    """The floors that an app breaks, or with on_the_line the floors that an app sits exactly on:
    a value on a floor is no verdict."""
    apps = rule.apps if rule.apps is not None else tuple(reader.per_app)
    reasons: list[str] = []
    for app in apps:
        for line in rule.floors:
            measured = reader.per_app[app][line.metric]
            if on_the_line and measured == line.value:
                reasons.append(
                    f"The app {app!r} is exactly on the floor {line.text()} "
                    f"with {measured}, which is no verdict."
                )
            elif not on_the_line and line.is_broken_by(measured):
                reasons.append(f"The app {app!r} breaks the floor {line.text()} with {measured}.")
    return reasons
