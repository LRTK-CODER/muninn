import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from muninn.adapters.run_store import LocalRunStore
from muninn.cli.common import run_cost_text
from muninn.core.errors import RunNotFoundError
from muninn.core.flow import AuditNode, Flow
from muninn.core.models import SubagentRun, SubagentStatus
from muninn.core.results import AuditOutput
from muninn.flow.hunting import is_deferred_for_the_limit

LEDGER_FILE = "coverage-ledger.json"
FINDINGS_FILE = "findings.json"
CANDIDATE_VERIFIER = "candidate-verifier"
RECORD_VERIFIER = "record-verifier"
NOT_STARTED = "the sub-agent did not start"
VERIFIER_TOOLS = {"verify_candidates": CANDIDATE_VERIFIER, "verify_records": RECORD_VERIFIER}
SPAWN_TOOL = "spawn_subagent"
CUT_MARKERS = ("left out, no action needed", "more lines left out")

KINDS = (
    ("recon", re.compile(r"^recon")),
    ("hunt", re.compile(r"^hunter|critic")),
    ("candidate", re.compile(r"^(candidate|verifier)")),
    ("record", re.compile(r"^(record|phase5)")),
)
PHASE_NAMES = (
    ("recon", "reconnaissance"),
    ("hunt", "hunt"),
    ("candidate", "candidate validation"),
    ("record", "record verification"),
    ("other", "other"),
)


class AuditRunError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class FlowOptions:
    model: str
    bookkeeping: str
    hunting_minutes: float | None
    max_subagents: int
    critic_rounds: int


@dataclass(frozen=True, slots=True)
class RecordCounts:
    confirmed: int
    needs_validation: int
    rejected: int


@dataclass(frozen=True, slots=True)
class VerifierUse:
    """What one verifier tool started: how many sub-agents, and the seconds from the first start to
    the last end of a verifier that finished, None when none did."""

    verifiers: int
    seconds: float | None


@dataclass(frozen=True, slots=True)
class PhaseTime:
    """The seconds from the start of the main conversation at which the first sub-agent of a kind
    started and the last one ended."""

    name: str
    starts_at: float
    ends_at: float


@dataclass(frozen=True, slots=True)
class AuditRun:
    """One audit run as the run store and the node folder say it. `end`, `reason`, `records` and
    `refused_hunters` are None when the node saved no result or the flow has no hunting limit;
    `deferred_units` is None when the output folder has no ledger or the ledger cannot be read."""

    project: str
    run_id: str
    options: FlowOptions
    end: str | None
    reason: str | None
    records: RecordCounts | None
    subagents: int
    seconds: float
    model_calls: int
    cost: str
    deferred_units: int | None
    refused_hunters: int | None
    candidate_verifiers: VerifierUse | None
    record_verifiers: VerifierUse | None
    phases: tuple[PhaseTime, ...]
    after_last_subagent_seconds: float


def read_audit_run(store: LocalRunStore, run_id: str) -> AuditRun:
    try:
        run = store.get_run(run_id)
    except RunNotFoundError as error:
        raise AuditRunError(f"run {run_id} does not exist") from error
    audit_nodes = [node for node in store.list_node_runs(run_id) if node.kind == "audit"]
    if not audit_nodes:
        raise AuditRunError(f"run {run_id} has no audit node")
    if len(audit_nodes) > 1:
        raise AuditRunError(f"run {run_id} has more than one audit node")
    node_id = audit_nodes[0].node_id
    options = _options(store, run_id, node_id)
    saved = store.read_node_result(run_id, node_id)
    output = None if saved is None else _output(saved, run_id)
    messages = store.read_messages(run_id, node_id)
    moments = [datetime.fromisoformat(message["at"]) for message in messages]
    zero = moments[0] if moments else None
    seconds = (moments[-1] - moments[0]).total_seconds() if moments else 0.0
    subagents = store.list_subagents(run_id, node_id)
    spans = _spans(subagents, zero)
    started_by_tools = _started_by_tools(messages, subagents)
    return AuditRun(
        project=run.project,
        run_id=run_id,
        options=options,
        end=None if output is None else output.run_status,
        reason=None if output is None else output.incomplete_reason,
        records=None if output is None else _counts(output.records),
        subagents=len(subagents),
        seconds=seconds,
        model_calls=sum(1 for message in messages if message["role"] == "assistant"),
        cost=run_cost_text(store, run_id),
        deferred_units=_deferred_units(store.node_output(run_id, node_id)),
        refused_hunters=_refused(output),
        candidate_verifiers=_verifier_use(started_by_tools[CANDIDATE_VERIFIER]),
        record_verifiers=_verifier_use(started_by_tools[RECORD_VERIFIER]),
        phases=_phases(spans),
        after_last_subagent_seconds=(
            seconds - max(end for _, _, end in spans) if spans else seconds
        ),
    )


def _options(store: LocalRunStore, run_id: str, node_id: str) -> FlowOptions:
    flow = Flow.model_validate_json(store.read_flow(run_id))
    node = next(node for node in flow.nodes if isinstance(node, AuditNode) and node.id == node_id)
    return FlowOptions(
        model=str(node.model),
        bookkeeping=node.bookkeeping,
        hunting_minutes=node.hunting_minutes,
        max_subagents=node.max_subagents,
        critic_rounds=node.critic_rounds,
    )


def _output(saved: dict[str, Any], run_id: str) -> AuditOutput:
    try:
        return AuditOutput.from_json(saved)
    except (ValueError, ValidationError) as error:
        raise AuditRunError(f"the audit result of run {run_id} is not readable: {error}") from error


def _refused(output: AuditOutput | None) -> int | None:
    if output is None or output.hunting is None:
        return None
    return output.hunting.refused_hunters


def _counts(records: dict[str, int]) -> RecordCounts:
    return RecordCounts(
        confirmed=records.get("confirmed", 0),
        needs_validation=records.get("needs_validation", 0),
        rejected=records.get("rejected", 0),
    )


def _deferred_units(output: Path | None) -> int | None:
    path = None if output is None else output / LEDGER_FILE
    if path is None or not path.is_file():
        return None
    try:
        units = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(units, list) or not all(isinstance(unit, dict) for unit in units):
            return None
        return sum(1 for unit in units if is_deferred_for_the_limit(unit))
    except (OSError, ValueError, TypeError):
        return None


def _kind(agent_id: str | None) -> str:
    name = agent_id or ""
    return next((kind for kind, pattern in KINDS if pattern.search(name)), "other")


def _spans(subagents: list[SubagentRun], zero: datetime | None) -> list[tuple[str, float, float]]:
    if zero is None:
        return []
    return [
        (
            _kind(sub.agent_id),
            (sub.started_at - zero).total_seconds(),
            ((sub.finished_at or sub.started_at) - zero).total_seconds(),
        )
        for sub in subagents
        if not _was_refused(sub)
    ]


def _was_refused(sub: SubagentRun) -> bool:
    """muninn saves a hunter that reached a free slot after the hunting time as a failed record
    whose times are the moment of the refusal."""
    return sub.status is SubagentStatus.FAILED and (sub.error or "").startswith(NOT_STARTED)


def _phases(spans: list[tuple[str, float, float]]) -> tuple[PhaseTime, ...]:
    phases = []
    for kind, name in PHASE_NAMES:
        of_kind = [(start, end) for found, start, end in spans if found == kind]
        if of_kind:
            phases.append(PhaseTime(name, min(s for s, _ in of_kind), max(e for _, e in of_kind)))
    return tuple(phases)


def _tool_calls(messages: list[dict[str, Any]]) -> list[tuple[dict[str, Any], datetime]]:
    return [
        (call, datetime.fromisoformat(message["at"]))
        for message in messages
        if message["role"] == "assistant"
        for call in message.get("tool_calls") or []
    ]


def _started_by_tools(
    messages: list[dict[str, Any]], subagents: list[SubagentRun]
) -> dict[str, list[SubagentRun]]:
    """The sub-agents that each verifier tool started. The stored answer of a call of the tool names
    the agent ID of each verifier it ran. When muninn cut lines out of an answer, the verifiers of
    those lines are the sub-agents of the tool's ID prefix that started between the call and its
    answer, leaving out the ones that spawn_subagent started."""
    calls = {call["id"]: (call["name"], at) for call, at in _tool_calls(messages)}
    spawned = {
        (call.get("args") or {}).get("agent_id")
        for call, _ in _tool_calls(messages)
        if call["name"] == SPAWN_TOOL
    }
    found: dict[str, set[str]] = {CANDIDATE_VERIFIER: set(), RECORD_VERIFIER: set()}
    for message in messages:
        name, opened = calls.get(message.get("tool_call_id"), ("", None))
        prefix = VERIFIER_TOOLS.get(name)
        if prefix is None or opened is None:
            continue
        content = str(message["content"])
        named = re.findall(rf"^.* \| ({re.escape(prefix)}-[^\s|]+) \|", content, re.MULTILINE)
        found[prefix].update(named)
        if any(marker in content for marker in CUT_MARKERS):
            closed = datetime.fromisoformat(message["at"])
            found[prefix].update(
                sub.agent_id
                for sub in subagents
                if sub.agent_id
                and sub.agent_id.startswith(f"{prefix}-")
                and sub.agent_id not in spawned
                and opened <= sub.started_at <= closed
            )
    return {
        prefix: [sub for sub in subagents if sub.agent_id in ids] for prefix, ids in found.items()
    }


def _verifier_use(started: list[SubagentRun]) -> VerifierUse | None:
    if not started:
        return None
    first = min(sub.started_at for sub in started)
    ends = [sub.finished_at for sub in started if sub.finished_at is not None]
    return VerifierUse(len(started), (max(ends) - first).total_seconds() if ends else None)
