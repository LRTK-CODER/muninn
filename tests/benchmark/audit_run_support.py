import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from audit_fixtures import (
    ALL_REFS,
    ledger_unit,
    needs_validation_record,
    rejected_record,
)
from demo import create_project
from muninn.adapters.run_store import LocalRunStore
from muninn.core.models import (
    Billing,
    NodeRun,
    NodeStatus,
    Run,
    RunStatus,
    SubagentRun,
    SubagentStatus,
)

START = datetime(2026, 11, 27, 0, 10, 39, tzinfo=UTC)
RUN_ID = "20261127-001039-a825"
OTHER_RUN_ID = "20261127-003735-9f59"

FLOW_JSON: dict[str, Any] = {
    "name": "audit",
    "model": "openai:gpt-6-luna",
    "nodes": [
        {
            "id": "audit",
            "kind": "audit",
            "model": "openai:gpt-6-luna",
            "skill": {"name": "security-audit", "digest": "0" * 64},
            "task": "Audit the code.",
            "max_subagents": 8,
            "critic_rounds": 2,
            "bookkeeping": "muninn",
            "hunting_minutes": 10.0,
        }
    ],
}


REFUSED_ERROR = "the sub-agent did not start: the hunting time ended while it waited for a slot"


def at(seconds: float) -> datetime:
    return START + timedelta(seconds=seconds)


@dataclass(frozen=True, slots=True)
class Sub:
    agent_id: str | None
    start: float
    end: float | None
    refused: bool = False
    manual: bool = False


@dataclass(frozen=True, slots=True)
class ToolCall:
    """One call of the main agent and its answer, as the stored conversation holds them."""

    name: str
    args: dict[str, Any]
    at: float
    answered_at: float
    content: str


DEFAULT_SUBS = (
    Sub("recon-product", 18, 71),
    Sub("hunter-sqli", 131, 192),
    Sub("hunter-jwt", 140, 200),
    Sub("critic-wave1", 203, 302),
    Sub("candidate-verifier-1", 641, 700),
    Sub("candidate-verifier-2", 641, 748),
    Sub("record-verifier-1", 760, 790),
    Sub("record-verifier-2", 760, 805),
)

DEFAULT_RESULT: dict[str, Any] = {
    "schema": "audit-output/1",
    "run_status": "incomplete",
    "incomplete_reason": "The mandatory 10-minute hunting window expired.",
    "records": {"confirmed": 0, "needs_validation": 2, "rejected": 1},
    "subagents": 8,
    "ledger": {"exit_code": 0, "output": "PASS: 3 coverage units valid\n"},
    "findings": {"exit_code": 0, "output": "PASS: 3 findings valid\n"},
    "files": ["coverage-ledger.json", "findings.json"],
    "hunting": {"minutes": 10.0, "reached": True, "deferred_units": 0, "refused_hunters": 1},
}


def deferred_unit(coverage_id: str, refs: dict[str, str], reason: str) -> dict[str, Any]:
    unit = ledger_unit(coverage_id, refs)
    unit.update(status="deferred", unresolved=[reason])
    return unit


def default_ledger() -> list[dict[str, Any]]:
    return [
        deferred_unit("unit-1", ALL_REFS[0], "hunting_time_over: critic-wave1 named it"),
        deferred_unit("unit-2", ALL_REFS[1], "hunting_time_over"),
        deferred_unit("unit-3", ALL_REFS[2], "the main agent could not reach it"),
    ]


def default_findings() -> list[dict[str, Any]]:
    return [
        needs_validation_record("src-handler-missing-check"),
        needs_validation_record("src-parser-size-hypothesis"),
        rejected_record(),
    ]


def record_audit_run(
    store: LocalRunStore,
    root: Path,
    *,
    run_id: str = RUN_ID,
    project: str = "demo",
    result: dict[str, Any] | None = DEFAULT_RESULT,
    subs: tuple[Sub, ...] = DEFAULT_SUBS,
    model_calls: int = 3,
    conversation_seconds: float = 880,
    node_cost: float | None = 0.29,
    sub_billing: Billing = Billing.API,
    ledger: list[dict[str, Any]] | None = None,
    findings: list[dict[str, Any]] | None = None,
    flow: dict[str, Any] = FLOW_JSON,
    calls: tuple[ToolCall, ...] | None = None,
) -> str:
    if project not in {known.name for known in store.list_projects()}:
        create_project(store, root / project, project)
    store.create_run(
        Run(
            id=run_id,
            project=project,
            flow_name="audit",
            flow_sha256="0" * 64,
            source_snapshot=store.get_project(project).source_snapshot,
            status=RunStatus.SUCCEEDED,
            started_at=START,
        )
    )
    store.write_flow(run_id, json.dumps(flow))
    store.save_node_run(
        NodeRun(
            run_id=run_id,
            node_id="audit",
            position=0,
            kind="audit",
            status=NodeStatus.SUCCEEDED,
            started_at=START,
            ended_at=at(conversation_seconds),
            model="openai:gpt-6-luna",
            billing=Billing.API,
            cost_usd=node_cost,
        )
    )
    write_conversation(
        store,
        run_id,
        model_calls,
        conversation_seconds,
        verifier_calls(subs) if calls is None else calls,
    )
    for number, sub in enumerate(subs, start=1):
        store.save_subagent(
            run_id,
            "audit",
            SubagentRun(
                number=number,
                role="general",
                model="openai:gpt-6-luna",
                billing=sub_billing,
                status=SubagentStatus.FAILED if sub.refused else SubagentStatus.DONE,
                started_at=at(sub.start),
                finished_at=None if sub.end is None else at(sub.end),
                error=REFUSED_ERROR if sub.refused else None,
                agent_id=sub.agent_id,
            ),
        )
    if result is not None:
        store.write_node_result(run_id, "audit", result)
    write_output(store, run_id, ledger, findings)
    return run_id


VERIFIER_TOOLS = (
    ("candidate-verifier", "verify_candidates"),
    ("record-verifier", "verify_records"),
)


def reply_path(agent_id: str) -> str:
    return f"/replies/{agent_id}.json"


def verifier_calls(subs: tuple[Sub, ...]) -> tuple[ToolCall, ...]:
    """The calls of the verifier tools that started the verifiers among `subs`, and the
    spawn_subagent calls that started the ones marked manual."""
    calls: list[ToolCall] = []
    for prefix, tool in VERIFIER_TOOLS:
        started = [s for s in subs if (s.agent_id or "").startswith(prefix) and not s.manual]
        if started:
            ids = [str(s.agent_id) for s in started]
            lines = [f"{tool}: {len(ids)} verifiers ran: {len(ids)} applied"] + [
                f"fp-{n} | {agent_id} | needs_validation | applied | {reply_path(agent_id)}"
                for n, agent_id in enumerate(ids, start=1)
            ]
            opened = max(0.0, min(s.start for s in started) - 5)
            closed = max(s.end or s.start for s in started) + 0.5
            calls.append(ToolCall(tool, {"prompt": "verify"}, opened, closed, "\n".join(lines)))
    for sub in subs:
        if sub.manual:
            args = {"role": "general", "prompt": "check it", "agent_id": sub.agent_id}
            calls.append(
                ToolCall(
                    "spawn_subagent", args, max(0.0, sub.start - 1), (sub.end or sub.start), "{}"
                )
            )
    return tuple(calls)


def write_conversation(
    store: LocalRunStore,
    run_id: str,
    model_calls: int,
    conversation_seconds: float,
    calls: tuple[ToolCall, ...] = (),
) -> None:
    regular = max(1, model_calls - len(calls))
    messages: list[tuple[float, dict[str, Any]]] = [(0, {"role": "system", "content": "system"})]
    for number in range(1, regular + 1):
        moment = conversation_seconds * number / regular
        messages.append((moment, {"role": "assistant", "content": "assistant"}))
        if number < regular:
            messages.append((moment + 1, {"role": "tool", "content": "tool"}))
    for number, call in enumerate(calls, start=1):
        call_id = f"call_{number}"
        tool_call = {"id": call_id, "name": call.name, "args": call.args}
        messages.append((call.at, {"role": "assistant", "content": "", "tool_calls": [tool_call]}))
        messages.append(
            (call.answered_at, {"role": "tool", "content": call.content, "tool_call_id": call_id})
        )
    for moment, message in sorted(messages, key=lambda item: item[0]):
        store.append_message(run_id, "audit", {**message, "at": at(moment).isoformat()})


def write_output(
    store: LocalRunStore,
    run_id: str,
    ledger: list[dict[str, Any]] | None,
    findings: list[dict[str, Any]] | None,
) -> None:
    folder = store.fresh_node_output(run_id, "audit")
    (folder / "coverage-ledger.json").write_text(
        json.dumps(default_ledger() if ledger is None else ledger), encoding="utf-8"
    )
    (folder / "findings.json").write_text(
        json.dumps(default_findings() if findings is None else findings), encoding="utf-8"
    )
