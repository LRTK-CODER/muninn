import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from muninn.core.errors import InvalidIdentifierError

type JsonObject = dict[str, Any]

_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_RUN_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{4}")
_CHAT_NOTE = re.compile(rf"chat with ({_IDENTIFIER.pattern}) of ({_RUN_ID.pattern})")
_UPDATE_NOTE = re.compile(rf"update by chat with ({_IDENTIFIER.pattern}) of ({_RUN_ID.pattern})")


def validate_identifier(value: str, what: str) -> str:
    if not _IDENTIFIER.fullmatch(value):
        raise InvalidIdentifierError(
            f"invalid {what} {value!r}: use 1-64 letters, digits, '.', '_' or '-', "
            "starting with a letter or digit"
        )
    return value


def new_run_id(now: datetime) -> str:
    return f"{now.astimezone(UTC):%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"


class RunStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    STOPPED = "stopped"


class NodeStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class Billing(StrEnum):
    SUBSCRIPTION = "subscription"
    API = "api"


@dataclass(frozen=True, slots=True)
class Project:
    name: str
    source: str
    source_snapshot: str
    created_at: datetime

    def __post_init__(self) -> None:
        validate_identifier(self.name, "project name")


@dataclass(frozen=True, slots=True, kw_only=True)
class Run:
    id: str
    project: str
    flow_name: str
    flow_sha256: str
    source_snapshot: str
    status: RunStatus
    started_at: datetime
    note: str | None = None
    stop_reason: str | None = None
    ended_at: datetime | None = None

    def __post_init__(self) -> None:
        if not _RUN_ID.fullmatch(self.id):
            raise InvalidIdentifierError(f"invalid run id {self.id!r}")


class ChatKind(StrEnum):
    QUESTION = "question"
    UPDATE = "update"


@dataclass(frozen=True, slots=True)
class ChatMark:
    node_id: str
    source_run_id: str
    kind: ChatKind = ChatKind.QUESTION


def chat_note(node_id: str, source_run_id: str) -> str:
    return f"chat with {node_id} of {source_run_id}"


def update_note(node_id: str, source_run_id: str) -> str:
    return f"update by chat with {node_id} of {source_run_id}"


def note_is_chat_mark(note: str) -> bool:
    return _CHAT_NOTE.fullmatch(note) is not None or _UPDATE_NOTE.fullmatch(note) is not None


def chat_mark(run: Run) -> ChatMark | None:
    """The kind, node and source run of a run that `node chat` made, or None."""
    if run.note is None:
        return None
    for pattern, kind in ((_CHAT_NOTE, ChatKind.QUESTION), (_UPDATE_NOTE, ChatKind.UPDATE)):
        if found := pattern.fullmatch(run.note):
            return ChatMark(found[1], found[2], kind)
    return None


@dataclass(frozen=True, slots=True, kw_only=True)
class NodeRun:
    run_id: str
    node_id: str
    position: int
    kind: str
    status: NodeStatus
    started_at: datetime | None = None
    ended_at: datetime | None = None
    model: str | None = None
    billing: Billing | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = 0.0
    tool_calls: int = 0
    error: str | None = None

    def __post_init__(self) -> None:
        validate_identifier(self.node_id, "node id")


type SubagentRole = Literal["research", "general"]


class SubagentStatus(StrEnum):
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


@dataclass(frozen=True, slots=True, kw_only=True)
class SubagentRun:
    """One sub-agent of an audit node: what it ran on, how it ended, and what its conversation
    used, the calls of the summarizer that shortened it included."""

    number: int
    role: SubagentRole
    model: str
    billing: Billing
    status: SubagentStatus
    started_at: datetime
    finished_at: datetime | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cost_usd: float | None = 0.0
    model_calls: int = 0
    model_retries: int = 0
    send_backs: int = 0
    tool_calls: int = 0
    error: str | None = None
    agent_id: str | None = None
