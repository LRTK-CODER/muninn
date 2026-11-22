from pathlib import Path

from muninn.core.errors import ToolUnavailableError
from muninn.core.tool_definition import ToolDefinition
from muninn.core.tool_execution import ToolExecution


class NoToolRunner:
    """A tool runner for a build that cannot start containers. It refuses every tool."""

    def prepare(self, tool: ToolDefinition) -> None:
        raise _unavailable(tool)

    def run(self, tool: ToolDefinition, source: Path, run_id: str, node_id: str) -> ToolExecution:
        raise _unavailable(tool)


def _unavailable(tool: ToolDefinition) -> ToolUnavailableError:
    return ToolUnavailableError(
        f"tool {tool.name} cannot run: this build of muninn has no container runner yet"
    )
