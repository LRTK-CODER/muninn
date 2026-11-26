import json
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from muninn.flow.ports import SkillScripts

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js on PATH")

UNUSUAL_REFS = {
    "surface": "src/café/routes.ts#GET /files/:name",
    "boundary": "src/authz.ts#require Owner",
    "subsystem": "packages/api",
    "attack_class": "ATTACK-CLASSES.md#Access control",
}
ROUTER_REFS = {
    "surface": "src/router.ts#POST /users/:id",
    "boundary": "src/authz.ts#requireOwner",
    "subsystem": "packages/api",
    "attack_class": "ATTACK-CLASSES.md#Access control",
}
ADMIN_REFS = {
    "surface": "src/admin.ts#DELETE /admin/users",
    "boundary": "src/authz.ts#requireAdmin",
    "subsystem": "packages/admin",
    "attack_class": "ATTACK-CLASSES.md#Access control",
}
ALL_REFS = [UNUSUAL_REFS, ROUTER_REFS, ADMIN_REFS]
BILLING_REFS = {
    "surface": "src/billing.ts#POST /invoices/:id",
    "boundary": "src/authz.ts#requireAccountant",
    "subsystem": "packages/billing",
    "attack_class": "ATTACK-CLASSES.md#Access control",
}
UNIT_REFS = [*ALL_REFS, BILLING_REFS]


def source_check(agent_id: str = "hunter-1") -> dict[str, Any]:
    return {
        "agent_id": agent_id,
        "reviewed_paths": ["src/router.ts"],
        "invariant": "The route checks object ownership.",
        "method": "source",
        "result": "The owner check applies before the update.",
        "artifact": None,
    }


def ledger_unit(
    coverage_id: str, refs: dict[str, str], fingerprints: tuple[str, ...] = ()
) -> dict[str, Any]:
    unit: dict[str, Any] = {
        "coverage_id": coverage_id,
        "canonical_refs": refs,
        "surface": refs["surface"],
        "boundary": refs["boundary"],
        "subsystem": refs["subsystem"],
        "attack_class": refs["attack_class"],
        "starting_paths": ["src/router.ts", "src/authz.ts"],
        "ordinary_attack_class_block": "ATTACK-CLASSES.md#Access control",
        "selected_companion_blocks": [],
        "excluded_blocks": [],
        "prior_status": "new",
        "attempts": [],
        "wave": 1,
        "status": "planned",
        "agent_id": None,
        "reviewed_paths": [],
        "local_checks": [],
        "result_fingerprints": [],
        "unresolved": [],
    }
    if fingerprints:
        unit.update(
            status="candidate",
            agent_id="hunter-1",
            reviewed_paths=["src/router.ts"],
            local_checks=[source_check()],
            result_fingerprints=list(fingerprints),
        )
    return unit


def new_unit_arguments(refs: dict[str, str], **extra: Any) -> dict[str, Any]:
    """The arguments of one unit of add_units: only what the agent gives."""
    return {
        "canonical_refs": refs,
        "surface": f"Surface of {refs['surface']}",
        "boundary": f"Boundary of {refs['boundary']}",
        "subsystem": f"Subsystem {refs['subsystem']}",
        "attack_class": "Access control",
        "starting_paths": ["src/router.ts", "src/authz.ts"],
        **extra,
    }


def unit_with_status(
    coverage_id: str, refs: dict[str, str], status: str, fingerprints: tuple[str, ...] = ()
) -> dict[str, Any]:
    """A valid unit in the given state. Only a candidate lists fingerprints."""
    if status == "candidate":
        return ledger_unit(coverage_id, refs, fingerprints)
    unit = ledger_unit(coverage_id, refs)
    if status in ("in_progress", "covered"):
        unit.update(status=status, agent_id="hunter-1")
    if status == "covered":
        unit.update(reviewed_paths=["src/router.ts"], local_checks=[source_check()])
    return unit


def ledger_of(
    scripts: SkillScripts, statuses: Sequence[str], fingerprints: tuple[str, ...] = ()
) -> str:
    """A sorted ledger with one unit for each status, in the order of UNIT_REFS. The candidates
    list one of `fingerprints` each, in order."""
    spare = iter(fingerprints)
    units = [
        unit_with_status(
            scripts.coverage_id(refs),
            refs,
            status,
            (next(spare),) if status == "candidate" else (),
        )
        for refs, status in zip(UNIT_REFS, statuses, strict=False)
    ]
    return scripts.sorted_ledger(json.dumps(units))


def attempt_of(agent_id: str) -> dict[str, Any]:
    return {
        "wave": 1,
        "status": "covered",
        "agent_id": agent_id,
        "reviewed_paths": ["src/router.ts"],
        "local_checks": [source_check(agent_id)],
        "result_fingerprints": [],
        "unresolved": [],
        "reassignment_reason": "The first hunter stopped before the handler.",
    }


def reassigned_ledger(scripts: SkillScripts, fingerprints: tuple[str, ...], old: str) -> str:
    """A ledger whose first unit was reassigned: hunter-2 owns it now, `old` owned it before."""
    units = [
        ledger_unit(scripts.coverage_id(refs), refs, fingerprints[index : index + 1])
        for index, refs in enumerate(ALL_REFS)
    ]
    units[0].update(
        wave=2,
        agent_id="hunter-2",
        attempts=[attempt_of(old)],
        local_checks=[source_check("hunter-2")],
    )
    return scripts.sorted_ledger(json.dumps(units))


def source_point(
    kind: str = "entrypoint", file: str = "src/handler.c", line: int = 10
) -> dict[str, Any]:
    return {
        "kind": kind,
        "file": file,
        "line": line,
        "scope": "handle",
        "description": "Attacker data reaches the operation.",
    }


def evidence() -> dict[str, Any]:
    return {
        "file": "src/handler.c",
        "line": 10,
        "description": "The source performs the operation without the required check.",
    }


def confirmed_record(fingerprint: str = "src-handler-missing-check") -> dict[str, Any]:
    return {
        "verdict": "confirmed",
        "fingerprint": fingerprint,
        "title": "Missing ownership check",
        "description": "An attacker can reach an operation without the intended ownership check.",
        "root_cause": "handle omits the ownership check before changing the object.",
        "intended_behavior": "Only the object's owner can change it.",
        "trace": [source_point("entrypoint"), source_point("sink", "src/store.c", 30)],
        "evidence": [evidence()],
        "conditions": [],
        "execution": {
            "attacker_perspective": "An unprivileged remote user with their own account.",
            "payloads": ["An object identifier owned by another user."],
            "instructions": ["Submit the identifier through the public operation."],
            "observed_result": "The other user's object changes.",
        },
        "remediation": {"strategy": "Check ownership before the state change."},
        "severity": {
            "likelihood": {"score": "medium", "reason": "The operation is directly reachable."},
            "impact": {"score": "medium", "reason": "The attacker changes one protected object."},
            "overall_severity": "medium",
        },
        "confidence": {"score": "high", "reason": "The source path and result were reproduced."},
    }


def needs_validation_record(fingerprint: str = "src-parser-size-hypothesis") -> dict[str, Any]:
    return {
        "verdict": "needs_validation",
        "fingerprint": fingerprint,
        "title": "Unchecked parsed size",
        "description": "A parsed size may reach an allocation without a limit.",
        "claimed_root_cause": "parse_size may pass an unbounded value to allocate.",
        "trace": [source_point()],
        "evidence": [evidence()],
        "blockers": ["The generated parser source is absent from this checkout."],
        "validation_plan": {"local": "Generate the parser and submit an oversized input."},
    }


def rejected_record(fingerprint: str = "src-router-auth-bypass") -> dict[str, Any]:
    return {
        "verdict": "rejected",
        "fingerprint": fingerprint,
        "title": "Authorization bypass in router",
        "description": "The candidate claimed a route bypassed authorization.",
        "claimed_root_cause": "dispatch was claimed to skip the authorization wrapper.",
        "trace": [source_point("sink")],
        "evidence": [evidence()],
        "reason": "All routes pass through the authorization wrapper before dispatch.",
    }


def valid_ledger(scripts: SkillScripts, fingerprints: tuple[str, ...]) -> str:
    units = [
        ledger_unit(scripts.coverage_id(refs), refs, fingerprints[index : index + 1])
        for index, refs in enumerate(ALL_REFS)
    ]
    return scripts.sorted_ledger(json.dumps(units))


def valid_records() -> list[dict[str, Any]]:
    return [
        needs_validation_record("src-handler-missing-check"),
        needs_validation_record(),
        rejected_record(),
    ]


def write_output(
    folder: Path,
    *,
    ledger: str,
    records: list[dict[str, Any]],
    metadata: dict[str, Any] | None = None,
) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "coverage-ledger.json").write_text(ledger, encoding="utf-8")
    (folder / "findings.json").write_text(json.dumps(records), encoding="utf-8")
    state = {"run_status": "complete"} if metadata is None else metadata
    (folder / "run-metadata.json").write_text(json.dumps(state), encoding="utf-8")
    return folder


def hunter_entry(
    coverage_id: str,
    disposition: str = "covered",
    fingerprints: tuple[str, ...] = (),
    unresolved: tuple[str, ...] = (),
    agent_id: str = "hunter-1",
) -> dict[str, Any]:
    """One unit of a hunter's reply, in the shape HUNTING.md gives."""
    return {
        "coverage_id": coverage_id,
        "disposition": disposition,
        "reviewed_paths": ["src/router.ts"],
        "checks": [source_check(agent_id)],
        "candidate_fingerprints": list(fingerprints),
        "unresolved": list(unresolved),
    }


def hunter_candidate(fingerprint: str) -> dict[str, Any]:
    """A candidate of a hunter's reply: a needs_validation record with proposed_verdict."""
    candidate = needs_validation_record(fingerprint)
    del candidate["verdict"]
    return {"proposed_verdict": "needs_validation", **candidate}


def hunter_reply(
    entries: Sequence[dict[str, Any]],
    candidates: Sequence[dict[str, Any]] = (),
    hardening: Sequence[str] = (),
    uncovered: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    return {
        "units": list(entries),
        "candidates": list(candidates),
        "hardening": list(hardening),
        "uncovered": list(uncovered),
    }


def candidate_verdict(decision: str, record: dict[str, Any]) -> dict[str, Any]:
    """A candidate verifier's reply."""
    return {"decision": decision, "record": record}
