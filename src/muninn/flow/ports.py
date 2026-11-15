from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from langchain_core.language_models import BaseChatModel

from muninn.core.flow import ModelSpec
from muninn.core.models import Billing, NodeStatus
from muninn.core.usage import Usage


def not_measured() -> Usage | None:
    return None


@dataclass(frozen=True, slots=True)
class ChatModel:
    """A model plus what the provider reports about the account it bills.

    `usage` returns the latest subscription usage seen in a response, or None when
    none was measured.
    """

    model: BaseChatModel
    billing: Billing
    usage: Callable[[], Usage | None] = not_measured


class ModelProvider(Protocol):
    def chat_model(self, spec: ModelSpec) -> ChatModel:
        """Return the chat model for spec, or raise ModelUnavailableError."""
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


RunEvent = NodeStarted | NodeProgress | NodeFinished


RunObserver = Callable[[RunEvent], None]


def ignore_events(event: RunEvent) -> None:
    pass
