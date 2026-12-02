from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.tools import BaseTool

from muninn.core.audit import ScriptRun
from muninn.core.flow import ModelSpec
from muninn.core.models import Billing, NodeStatus
from muninn.core.tool_definition import ToolDefinition
from muninn.core.tool_execution import ToolExecution
from muninn.core.usage import Usage
from muninn.flow.failed_calls import ModelDeclinedError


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
    none was measured. `summary_trigger_tokens` is the history size at which the model's
    conversations are summarized, or None to leave that to the engine.
    """

    model: BaseChatModel
    billing: Billing
    usage: Callable[[], Usage | None] = not_measured
    structured_output: StructuredOutput = StructuredOutput.STRICT_TOOL
    summary_trigger_tokens: int | None = None


class ModelProvider(Protocol):
    def chat_model(self, spec: ModelSpec) -> ChatModel:
        """Return the chat model for spec, or raise ModelUnavailableError."""
        ...


class CallSource(StrEnum):
    """What made a model call inside a conversation: the agent, or the summarizer that shortens
    its history."""

    AGENT = "agent"
    SUMMARIZATION = "summarization"


@dataclass(frozen=True, slots=True)
class RetryNotice:
    """A failed model call that is about to be tried again: why it failed, which retry this is out
    of how many, and how many seconds the engine waits first. `cost_unknown` says the provider may
    have processed the request, so what it cost is not known."""

    source: CallSource
    error: Exception
    attempt: int
    attempts: int
    wait: float
    cost_unknown: bool = False


class ModelCalls(Protocol):
    """Hears about every model call an engine makes for a conversation, the summarizer's included.

    The methods may be called from any thread.
    """

    def starting(self, conversation: str, source: CallSource, sent: Sequence[BaseMessage]) -> None:
        """Called before each call with the messages it sends. Raising stops the call and the run.

        A call that is tried again calls this again with the same messages: see `retrying`. The
        message that stands for the older messages a summarizer removed carries `lc_source:
        summarization` in its `additional_kwargs`.
        """
        ...

    def finished(self, conversation: str, source: CallSource, received: AIMessage) -> None:
        """Called with the reply of each call that `starting` let through."""
        ...

    def retrying(self, conversation: str, notice: RetryNotice) -> None:
        """Called when a call failed in a way that may pass, before the engine waits and sends the
        call again. `starting` is called again for the new try."""
        ...

    def cost_unknown(self, conversation: str) -> None:
        """Called when a call ended in an error, retries included, and the provider may have
        processed its request, so what it cost is not known. It is not a retry."""
        ...

    def declined(self, conversation: str, source: CallSource, error: ModelDeclinedError) -> None:
        """Called when the provider declined a call. The error carries the reply. The call is not
        tried again and the conversation stops, so `finished` is not called for that reply."""
        ...

    def replied(self, conversation: str, reply: ToolMessage) -> None:
        """Called with the reply of each tool call when it ends, before the next model call.

        The reply carries the id it keeps in the conversation, so `starting` sees the same message
        later and knows it is already known.
        """
        ...


@dataclass(frozen=True, slots=True)
class AgentSpec:
    """One conversation: its name, such as `main` or `sub-1`, its model, its system prompt and its
    tools. The engine adds no tool and no prompt text."""

    name: str
    model: ChatModel
    instructions: str
    tools: Sequence[BaseTool]


class AgentConversation(Protocol):
    def send(self, message: str) -> str:
        """Give the agent a user message, run it until it stops calling tools, and return its last
        text. A later call continues the same conversation, and the agent sees what came before."""
        ...


class AgentEngine(Protocol):
    def open(self, spec: AgentSpec, calls: ModelCalls) -> AgentConversation:
        """Open a new conversation that reports every model call it makes to `calls`."""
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


class SkillScripts(Protocol):
    def prepare(self) -> None:
        """Check that the skill's scripts can run, or raise ToolUnavailableError saying why not.

        This runs before any model is called.
        """
        ...

    def validate_coverage_ledger(self, path: Path) -> ScriptRun:
        """Run the skill's coverage ledger validator on the file."""
        ...

    def validate_findings(self, path: Path) -> ScriptRun:
        """Run the skill's findings validator on the file."""
        ...

    def coverage_id(self, canonical_refs: Mapping[str, str]) -> str:
        """The coverage ID of the references by the skill's rule, or ValueError with its message."""
        ...

    def sorted_ledger(self, ledger_json: str) -> str:
        """The ledger's JSON array with its units in the order the validator requires.

        Raises ValueError when the text is not a JSON array of objects with a string coverage_id.
        """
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


@dataclass(frozen=True, slots=True)
class UsageLimitReached:
    """A usage limit stopped the run. `resets_at` is when access comes back, if the limit says."""

    resets_at: datetime | None


RunEvent = NodeStarted | NodeProgress | NodeFinished | UsageLimitReached


RunObserver = Callable[[RunEvent], None]


def ignore_events(event: RunEvent) -> None:
    pass
