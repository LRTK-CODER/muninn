from io import StringIO

from rich.console import Console

from muninn.cli.progress import RunProgress
from muninn.core.models import NodeStatus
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
