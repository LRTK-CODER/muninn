import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from fakes import ScriptedChatModel, provider_for
from muninn.adapters.run_store import LocalRunStore
from muninn.cli import bench_scan
from muninn.cli.app import app
from muninn.core.models import RunStatus

runner = CliRunner()


def far(resets_at: datetime) -> str:
    return (
        "fakeshop: usage limit reached for AUTH. "
        f"Access comes back at {resets_at.astimezone():%Y-%m-%d %H:%M %Z}, later than the scan "
        "would wait. The scan stops here; scan again after that time."
    )


def scan(data_root: Path, flow: Path, model: ScriptedChatModel) -> Result:
    return runner.invoke(
        app,
        ["bench", "scan", "--set", "dev", "--flow", str(flow), "--data-root", str(data_root)],
        obj={"model_provider": provider_for(model)},
        env={"COLUMNS": "200"},
    )


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def test_a_limit_that_resets_in_days_stops_the_scan_without_a_wait(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    sleeps: list[float],
) -> None:
    model.limited.add("AUTH")
    resets_at = datetime.now(UTC) + timedelta(days=5)
    model.resets_at = resets_at

    result = scan(data_root, flow, model)

    assert result.exit_code == 1, result.output
    assert sleeps == [], "the scan waited for a limit that resets in days"
    assert far(resets_at) in result.stderr
    [run] = store.list_runs()
    assert run.status is RunStatus.STOPPED
    assert re.search(rf"fakeshop\s+│ {run.id}\s+│ started\s+│ stopped", result.output)


def test_a_limit_that_resets_within_the_waits_is_waited_for_and_resumed(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model.limited.add("AUTH")
    model.resets_at = datetime.now(UTC) + timedelta(minutes=30)
    slept: list[float] = []

    def lift_limit(seconds: float) -> None:
        slept.append(seconds)
        model.limited.clear()

    monkeypatch.setattr(bench_scan, "sleep", lift_limit)

    result = scan(data_root, flow, model)

    assert result.exit_code == 0, result.output
    assert slept == [20 * 60]
    assert "Access comes back later" not in result.stderr
    [run] = store.list_runs()
    assert run.status is RunStatus.SUCCEEDED


def test_a_limit_that_resets_later_than_the_waits_left_stops_the_scan(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock()
    monkeypatch.setattr(bench_scan, "utcnow", clock, raising=False)
    model.limited.add("AUTH")
    model.resets_at = clock.now + timedelta(minutes=20)
    slept: list[float] = []
    last_reset = model.resets_at

    def wait(seconds: float) -> None:
        slept.append(seconds)
        clock.now += timedelta(seconds=seconds)
        if len(slept) == 6:
            model.resets_at = clock.now + timedelta(hours=3)
            nonlocal last_reset
            last_reset = model.resets_at

    monkeypatch.setattr(bench_scan, "sleep", wait)

    result = scan(data_root, flow, model)

    assert result.exit_code == 1, result.output
    assert slept == [20 * 60] * 6, "six waits, then the 3 hours the limit needs do not fit"
    assert last_reset is not None
    assert far(last_reset) in result.stderr
    [run] = store.list_runs()
    assert run.status is RunStatus.STOPPED


def test_a_limit_that_resets_ten_minutes_before_the_last_wait_ends_is_waited_for(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock()
    monkeypatch.setattr(bench_scan, "utcnow", clock)
    model.limited.add("AUTH")
    twelve_waits = timedelta(seconds=bench_scan.MAX_RESUMES * bench_scan.WAIT_SECONDS)
    model.resets_at = clock.now + twelve_waits - timedelta(minutes=10)
    slept: list[float] = []

    def lift_limit(seconds: float) -> None:
        slept.append(seconds)
        model.limited.clear()

    monkeypatch.setattr(bench_scan, "sleep", lift_limit)

    result = scan(data_root, flow, model)

    assert result.exit_code == 0, result.output
    assert slept == [20 * 60], "the reset falls into the twelfth wait, so the scan waits"
    [run] = store.list_runs()
    assert run.status is RunStatus.SUCCEEDED


def test_a_limit_that_resets_ten_minutes_after_the_last_wait_ends_stops_the_scan(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock()
    monkeypatch.setattr(bench_scan, "utcnow", clock)
    model.limited.add("AUTH")
    twelve_waits = timedelta(seconds=bench_scan.MAX_RESUMES * bench_scan.WAIT_SECONDS)
    resets_at = clock.now + twelve_waits + timedelta(minutes=10)
    model.resets_at = resets_at

    result = scan(data_root, flow, model)

    assert result.exit_code == 1, result.output
    assert sleeps == [], "twelve waits end before the reset, so the scan does not wait"
    assert far(resets_at) in result.stderr
    [run] = store.list_runs()
    assert run.status is RunStatus.STOPPED


def test_a_limit_that_names_a_far_reset_only_at_the_last_resume_stops_the_scan_with_the_notice(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock()
    monkeypatch.setattr(bench_scan, "utcnow", clock)
    model.limited.add("AUTH")
    slept: list[float] = []
    resets_at = clock.now + timedelta(days=5)

    def wait(seconds: float) -> None:
        slept.append(seconds)
        clock.now += timedelta(seconds=seconds)
        if len(slept) == bench_scan.MAX_RESUMES:
            model.resets_at = resets_at

    monkeypatch.setattr(bench_scan, "sleep", wait)

    result = scan(data_root, flow, model)

    assert result.exit_code == 1, result.output
    assert slept == [20 * 60] * bench_scan.MAX_RESUMES
    assert far(resets_at) in result.stderr
    [run] = store.list_runs()
    assert run.status is RunStatus.STOPPED


def test_a_reset_ten_minutes_after_the_last_resume_is_named_since_no_wait_is_left(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock()
    monkeypatch.setattr(bench_scan, "utcnow", clock)
    model.limited.add("AUTH")
    slept: list[float] = []

    def wait(seconds: float) -> None:
        slept.append(seconds)
        clock.now += timedelta(seconds=seconds)
        if len(slept) == bench_scan.MAX_RESUMES:
            model.resets_at = clock.now + timedelta(minutes=10)

    monkeypatch.setattr(bench_scan, "sleep", wait)

    result = scan(data_root, flow, model)

    assert result.exit_code == 1, result.output
    assert slept == [20 * 60] * bench_scan.MAX_RESUMES
    assert model.resets_at is not None
    assert far(model.resets_at) in result.stderr, "no wait is left, so ten minutes are too late"
    [run] = store.list_runs()
    assert run.status is RunStatus.STOPPED


def test_a_limit_that_never_names_a_reset_prints_no_far_reset_line_after_the_last_resume(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    sleeps: list[float],
) -> None:
    model.limited.add("AUTH")

    result = scan(data_root, flow, model)

    assert result.exit_code == 1, result.output
    assert sleeps == [20 * 60] * bench_scan.MAX_RESUMES
    assert "Access comes back" not in result.stderr
    [run] = store.list_runs()
    assert run.status is RunStatus.STOPPED


def test_the_far_reset_line_writes_out_the_control_characters_of_the_stop_reason(
    store: LocalRunStore,
    data_root: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
    sleeps: list[float],
) -> None:
    model.limited.add("AUTH")
    model.limit_note = " request \x07"
    model.resets_at = datetime.now(UTC) + timedelta(days=5)

    result = scan(data_root, flow, model)

    assert result.exit_code == 1, result.output
    assert sleeps == []
    assert "\x07" not in result.stderr, "a raw control character reached the terminal"
    assert "AUTH request \\x07. Access comes back at" in result.stderr
