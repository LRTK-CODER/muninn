from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from langchain_core.language_models import BaseChatModel

from muninn.core.flow import ModelSpec
from muninn.core.models import Billing, NodeStatus
from muninn.core.tool_definition import ToolDefinition
from muninn.core.tool_execution import ToolExecution
from muninn.core.usage import Usage


def not_measured() -> Usage | None:
    return None


class StructuredOutput(StrEnum):
    """How a provider is made to return a result that fits the result schema."""

    STRICT_TOOL = "strict_tool"
    JSON_SCHEMA = "json_schema"


@dataclass(frozen=True, slots=True)
class ChatModel:
    """A model plus what the provider reports about the account it bills.

    `usage` returns the latest subscription usage seen in a response, or None when
    none was measured.
    """

    model: BaseChatModel
    billing: Billing
    usage: Callable[[], Usage | None] = not_measured
    structured_output: StructuredOutput = StructuredOutput.STRICT_TOOL


class ModelProvider(Protocol):
    def chat_model(self, spec: ModelSpec) -> ChatModel:
        """Return the chat model for spec, or raise ModelUnavailableError."""
        ...


class ToolRunner(Protocol):
    def prepare(self, tool: ToolDefinition) -> None:
        """Check that the tool can run, or raise ToolUnavailableError saying why not.

        This runs before any node of a run starts, so a missing engine or image fails the run
        before any model is called.
        """
        ...

    def run(self, tool: ToolDefinition, source: Path, run_id: str, node_id: str) -> ToolExecution:
        """Run the tool once on the project source and return what it did."""
        ...


@dataclass(frozen=True, slots=True)
class NodeStarted:
    node_id: str
    position: int
    total: int


@dataclass(frozen=True, slots=True)
class NodeProgress:
    node_id: str
    tool: str | None
    input_tokens: int
    output_tokens: int
    tool_calls: int
    usage: Usage | None = None


@dataclass(frozen=True, slots=True)
class NodeFinished:
    node_id: str
    status: NodeStatus
    seconds: float
    input_tokens: int
    output_tokens: int
    tool_calls: int
    error: str | None
    usage: Usage | None = None
    issues: int = 0


RunEvent = NodeStarted | NodeProgress | NodeFinished


RunObserver = Callable[[RunEvent], None]


def ignore_events(event: RunEvent) -> None:
    pass
