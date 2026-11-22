import json
import math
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


# LangGraph checkpoints a result as MessagePack, which holds integers of 64 bits at most.
_SMALLEST_INTEGER = -(2**63)
_LARGEST_INTEGER = 2**64 - 1


def _not_json(constant: str) -> object:
    raise ValueError(f"{constant} is not a JSON value")


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"{text} is too large for a number")
    return value


def _storable(text: str) -> int:
    value = int(text)
    if not _SMALLEST_INTEGER <= value <= _LARGEST_INTEGER:
        raise ValueError(f"the integer {text[:24]} is too large for a number muninn can store")
    return value


def tool_output(tool: ToolDefinition, execution: ToolExecution) -> ToolOutput:
    """The result a tool run gives later nodes, or ToolFailedError with the reason it has none."""
    if execution.problem is not None:
        raise ToolFailedError(f"tool {tool.name}: {execution.problem}")
    if execution.exit_code != 0:
        raise ToolFailedError(f"tool {tool.name} exited with code {execution.exit_code}")
    try:
        value = json.loads(
            execution.stdout, parse_constant=_not_json, parse_float=_finite, parse_int=_storable
        )
    except RecursionError as error:
        raise ToolFailedError(_cannot_store(tool, "it is nested too deeply")) from error
    except ValueError as error:
        raise ToolFailedError(
            f"tool {tool.name} did not print exactly one JSON value on stdout: {error}"
        ) from error
    result = ToolOutput(tool=tool.name, output=value)
    try:
        result.to_json()
    except (ValueError, RecursionError) as error:
        raise ToolFailedError(_cannot_store(tool, str(error))) from error
    return result


def _cannot_store(tool: ToolDefinition, reason: str) -> str:
    return f"tool {tool.name} printed JSON that muninn cannot store: {reason}"
