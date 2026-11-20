import json
from dataclasses import dataclass

from muninn.core.errors import ToolFailedError
from muninn.core.results import ToolOutput
from muninn.core.tool_definition import ToolDefinition


@dataclass(frozen=True, slots=True)
class ToolExecution:
    """What one run of a tool did.

    `exit_code` is None when muninn killed the container. `problem` is None, or the reason the run
    cannot be used, such as a timeout or output over the cap.
    """

    argv: list[str]
    image: str
    image_id: str
    exit_code: int | None
    seconds: float
    stdout: str
    stderr: str
    problem: str | None = None


def _not_json(constant: str) -> object:
    raise ValueError(f"{constant} is not a JSON value")


def tool_output(tool: ToolDefinition, execution: ToolExecution) -> ToolOutput:
    """The result a tool run gives later nodes, or ToolFailedError with the reason it has none."""
    if execution.problem is not None:
        raise ToolFailedError(f"tool {tool.name}: {execution.problem}")
    if execution.exit_code != 0:
        raise ToolFailedError(f"tool {tool.name} exited with code {execution.exit_code}")
    try:
        value = json.loads(execution.stdout, parse_constant=_not_json)
    except ValueError as error:
        raise ToolFailedError(
            f"tool {tool.name} did not print exactly one JSON value on stdout: {error}"
        ) from error
    return ToolOutput(tool=tool.name, output=value)
