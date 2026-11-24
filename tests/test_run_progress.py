import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from io import StringIO

import pytest
from rich.console import Console

from muninn.cli.common import format_usage
from muninn.cli.progress import RunProgress
from muninn.core.models import NodeStatus
from muninn.core.usage import Usage, UsageWindow
from muninn.flow.ports import NodeFinished, NodeProgress, NodeStarted


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def finished(status: NodeStatus = NodeStatus.SUCCEEDED, error: str | None = None) -> NodeFinished:
    return NodeFinished("auth", status, 252.0, 210_000, 9_400, 37, error)


def test_a_terminal_shows_a_live_status_line_and_keeps_one_line_per_node() -> None:
    clock = Clock()
    out = StringIO()
    console = Console(file=out, force_terminal=True, width=100, color_system=None)
    with RunProgress(console, clock) as progress:
        assert progress.status() == ""
        progress(NodeStarted("auth", 1, 3))
        assert progress.status() == "[2/3] auth  0s  0 tool calls  tokens 0/0"
        progress(NodeProgress("auth", "read_file", 100, 10, 1))
        assert progress.status().startswith(
            "[2/3] auth  0s  1 tool call  tokens 100/10  last: read"
        )
        clock.now += 252
        progress(NodeProgress("auth", "grep", 210_000, 9_400, 37))
        assert progress.status() == (
            "[2/3] auth  4m12s  37 tool calls  tokens 210k/9.4k  last: grep"
        )
        progress(NodeProgress("auth", None, 210_100, 9_400, 37))
        assert progress.status().endswith("last: grep")
        progress(finished())
        assert progress.status() == ""

    assert "[2/3] auth succeeded  4m12s  37 tool calls  tokens 210k/9.4k\n" in out.getvalue()
    assert "started" not in out.getvalue()


def test_a_pipe_gets_one_plain_line_per_node_start_and_finish() -> None:
    out = StringIO()
    with RunProgress(Console(file=out, force_terminal=False, width=40)) as progress:
        progress(NodeStarted("auth", 1, 3))
        progress(NodeProgress("auth", "grep", 1, 1, 1))
        progress(finished(NodeStatus.FAILED, "model  unavailable\nfor AUTH, a very long reason"))

    assert out.getvalue() == (
        "[2/3] auth started\n"
        "[2/3] auth failed  4m12s  37 tool calls  tokens 210k/9.4k"
        "  error: model unavailable for AUTH, a very long reason\n"
    )


NOW = datetime(2026, 11, 15, 0, 0, tzinfo=UTC)
LIMITS: Usage = (
    UsageWindow(300, 0.08, datetime(2026, 11, 15, 5, 6, tzinfo=UTC)),
    UsageWindow(10080, 1.0, datetime(2026, 11, 20, 3, 44, tzinfo=UTC)),
)
LIMITS_TEXT = "5h 8% (resets 14:06) · 7d 100% (resets 11-20 12:44)"


@pytest.fixture
def seoul(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "Asia/Seoul")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_usage_shows_each_window_in_local_time_with_the_date_only_when_not_today(
    seoul: None,
) -> None:
    assert format_usage(LIMITS, NOW) == LIMITS_TEXT
    assert format_usage((UsageWindow(90, 0.456, NOW),), NOW) == "90m 46% (resets 09:00)"


def test_unmeasured_usage_shows_nothing() -> None:
    assert format_usage(None) == ""
    assert format_usage(()) == ""


def test_the_live_status_line_shows_the_latest_usage_and_keeps_it_when_a_reading_is_missing(
    seoul: None,
) -> None:
    console = Console(file=StringIO(), force_terminal=True, width=200, color_system=None)
    with RunProgress(console, Clock(), lambda: NOW) as progress:
        progress(NodeStarted("auth", 0, 1))
        assert LIMITS_TEXT not in progress.status()
        progress(NodeProgress("auth", "grep", 1, 1, 1, LIMITS))
        assert progress.status() == (
            f"[1/1] auth  0s  1 tool call  tokens 1/1  last: grep\n{LIMITS_TEXT}"
        )
        progress(NodeProgress("auth", None, 2, 2, 1, None))
        assert LIMITS_TEXT in progress.status()


def test_both_usage_windows_stay_visible_on_an_80_column_terminal(seoul: None) -> None:
    out = StringIO()
    console = Console(file=out, force_terminal=True, width=80, color_system=None)
    with RunProgress(console, Clock(), lambda: NOW) as progress:
        progress(NodeStarted("endpoints", 0, 3))
        progress(NodeProgress("endpoints", "read_file", 97032, 2397, 27, LIMITS))
        console.print(progress)

    assert LIMITS_TEXT in out.getvalue()


def test_printed_lines_end_with_the_usage_seen_by_then(seoul: None) -> None:
    out = StringIO()
    with RunProgress(Console(file=out, force_terminal=False, width=200), Clock(), lambda: NOW) as p:
        p(NodeStarted("auth", 0, 1))
        p(NodeProgress("auth", "grep", 1, 1, 1, LIMITS))
        p(replace(finished(), usage=LIMITS))

    assert out.getvalue() == (
        "[1/1] auth started\n"
        f"[1/1] auth succeeded  4m12s  37 tool calls  tokens 210k/9.4k  {LIMITS_TEXT}\n"
    )


def test_a_finished_node_shows_how_many_issues_are_left_after_review() -> None:
    out = StringIO()
    with RunProgress(Console(file=out, force_terminal=False, width=200)) as progress:
        progress(NodeStarted("auth", 1, 3))
        progress(replace(finished(), issues=2))
        progress(NodeStarted("report", 2, 3))
        progress(replace(finished(), node_id="report", issues=1))

    assert out.getvalue().splitlines()[1].endswith("tokens 210k/9.4k  2 issues left")
    assert out.getvalue().splitlines()[3].endswith("tokens 210k/9.4k  1 issue left")


def test_the_live_status_line_writes_out_a_control_character_of_a_tool_name() -> None:
    out = StringIO()
    console = Console(file=out, force_terminal=True, width=100, color_system=None)
    progress = RunProgress(console)
    progress(NodeStarted("audit", 0, 1))
    progress(NodeProgress("audit", "evil\x1b[2J‮name", 1, 1, 1))

    console.print(progress)

    shown = out.getvalue()
    assert "\x1b[2J" not in shown
    assert "‮" not in shown
    assert "last: evil\\x1b[2J\\u202ename" in shown
