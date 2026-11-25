import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from types import TracebackType
from typing import Self

from rich.console import Console
from rich.live import Live
from rich.text import Text

from muninn.cli.common import format_seconds, format_usage, visible
from muninn.core.usage import Usage
from muninn.flow.ports import NodeFinished, NodeProgress, NodeStarted, RunEvent


@dataclass(slots=True)
class _Current:
    node_id: str
    position: int
    total: int
    started: float
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    last_tool: str | None = None

    @property
    def label(self) -> str:
        return f"[{self.position + 1}/{self.total}] {self.node_id}"


class RunProgress:
    def __init__(
        self,
        console: Console,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._console = console
        self._clock = clock
        self._now = now
        self._usage: Usage | None = None
        self._current: _Current | None = None
        self._live = (
            Live(self, console=console, refresh_per_second=4, transient=True)
            if console.is_terminal
            else None
        )

    def __enter__(self) -> Self:
        if self._live:
            self._live.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._live:
            self._live.stop()

    def __call__(self, event: RunEvent) -> None:
        match event:
            case NodeStarted():
                self._current = _Current(
                    event.node_id, event.position, event.total, started=self._clock()
                )
                if self._live is None:
                    self._print(f"{self._current.label} started")
            case NodeProgress() if self._current:
                self._see(event.usage)
                self._current.tool_calls = event.tool_calls
                self._current.input_tokens = event.input_tokens
                self._current.output_tokens = event.output_tokens
                self._current.last_tool = event.tool or self._current.last_tool
            case NodeFinished() if self._current:
                self._see(event.usage)
                line = (
                    f"{self._current.label} {event.status}  {format_seconds(event.seconds)}  "
                    f"{_usage(event.tool_calls, event.input_tokens, event.output_tokens)}"
                    f"{_issues(event.issues)}{self._limits()}"
                )
                if event.error:
                    line += visible(f"  error: {' '.join(event.error.split())}")
                self._current = None
                self._print(line)

    def status(self) -> str:
        current = self._current
        if current is None:
            return ""
        line = (
            f"{current.label}  {format_seconds(self._clock() - current.started)}  "
            f"{_usage(current.tool_calls, current.input_tokens, current.output_tokens)}"
        )
        if current.last_tool:
            line += visible(f"  last: {current.last_tool}")
        limits = format_usage(self._usage, self._now())
        return f"{line}\n{limits}" if limits else line

    def _see(self, usage: Usage | None) -> None:
        if usage is not None:
            self._usage = usage

    def _limits(self) -> str:
        text = format_usage(self._usage, self._now())
        return f"  {text}" if text else ""

    def __rich__(self) -> Text:
        return Text(self.status(), no_wrap=True, overflow="ellipsis")

    def _print(self, line: str) -> None:
        self._console.print(line, markup=False, highlight=False, soft_wrap=True)


def _usage(tool_calls: int, input_tokens: int, output_tokens: int) -> str:
    calls = f"{tool_calls} tool call" + ("" if tool_calls == 1 else "s")
    return f"{calls}  tokens {_compact(input_tokens)}/{_compact(output_tokens)}"


def _issues(count: int) -> str:
    if not count:
        return ""
    return f"  {count} issue" + (" left" if count == 1 else "s left")


def _compact(count: int) -> str:
    if count < 1000:
        return str(count)
    return f"{count / 1000:.1f}k" if count < 10_000 else f"{count // 1000}k"
