import json
import re
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any, Literal

import yaml

from devgates.rule import (
    BENCH_COMMANDS,
    Problems,
    RoundRule,
    fill,
    label_option,
    option_value,
    rule_from_data,
)


class SlotState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    LOST = "lost"


@dataclass(frozen=True, slots=True)
class Slot:
    """One run of the round. It goes pending, running, done, once, whatever its exit code."""

    id: str
    arguments: tuple[str, ...]
    label: str | None
    state: SlotState = SlotState.PENDING
    started_at: str | None = None
    ended_at: str | None = None
    exit_code: int | None = None
    pid: int | None = None
    run_ids: tuple[str, ...] = ()
    stdout: str | None = None
    stderr: str | None = None

    def with_changes(self, **changes: Any) -> "Slot":
        return replace(self, **changes)

    def is_bench(self) -> bool:
        return tuple(self.arguments[:2]) in BENCH_COMMANDS


@dataclass(frozen=True, slots=True)
class Manifest:
    name: str
    issue: int
    comment_id: int
    comment_url: str
    frozen_at: str
    body_sha256: str
    files: dict[str, str]
    rule: RoundRule
    slots: tuple[Slot, ...]
    commit: str | None = None

    def with_slot(self, slot: Slot) -> "Manifest":
        return replace(
            self, slots=tuple(slot if known.id == slot.id else known for known in self.slots)
        )

    def run_ids(self) -> tuple[str, ...]:
        seen: dict[str, None] = {}
        for slot in self.slots:
            seen.update(dict.fromkeys(slot.run_ids))
        return tuple(seen)


@dataclass(frozen=True, slots=True)
class Verdict:
    result: Literal["pass", "fail", "none"]
    reasons: tuple[str, ...]
    metrics: dict[str, float]
    per_app: dict[str, dict[str, float]]
    decided_at: str


def make_slots(rule: RoundRule) -> tuple[Slot, ...]:
    slots: list[Slot] = []
    apps: tuple[str | None, ...] = rule.apps if rule.apps is not None else (None,)
    for number in range(1, rule.rounds + 1):
        for app in apps:
            arguments = tuple(fill(argument, app, number) for argument in rule.command)
            label = fill(rule.label, app, number) if rule.label is not None else None
            is_bench = tuple(arguments[:2]) in BENCH_COMMANDS
            option = label_option(arguments)
            if is_bench and label is not None and option_value(arguments, option) is None:
                arguments = (*arguments, option, label)
            suffix = "" if app is None else "-" + re.sub(r"[^A-Za-z0-9_.-]", "-", app)
            slots.append(Slot(id=f"r{number}{suffix}", arguments=arguments, label=label))
    return tuple(slots)


def manifest_to_json(manifest: Manifest) -> str:
    document = {
        "name": manifest.name,
        "issue": manifest.issue,
        "comment_id": manifest.comment_id,
        "comment_url": manifest.comment_url,
        "frozen_at": manifest.frozen_at,
        "body_sha256": manifest.body_sha256,
        "files": manifest.files,
        "rule": yaml.safe_load(manifest.rule.to_yaml()),
        "slots": [_slot_data(slot) for slot in manifest.slots],
        "commit": manifest.commit,
    }
    return json.dumps(document, indent=2) + "\n"


def manifest_from_json(text: str) -> Manifest:
    document = json.loads(text)
    rule = rule_from_data(document["rule"])
    if isinstance(rule, Problems):
        raise TypeError("the rule in the manifest does not parse: " + " ".join(rule.sentences))
    return Manifest(
        name=document["name"],
        issue=document["issue"],
        comment_id=document["comment_id"],
        comment_url=document["comment_url"],
        frozen_at=document["frozen_at"],
        body_sha256=document["body_sha256"],
        files=dict(document["files"]),
        rule=rule,
        slots=tuple(_slot_from_data(item) for item in document["slots"]),
        commit=document.get("commit"),
    )


def _slot_data(slot: Slot) -> dict[str, Any]:
    return {
        "id": slot.id,
        "arguments": list(slot.arguments),
        "label": slot.label,
        "state": slot.state.value,
        "started_at": slot.started_at,
        "ended_at": slot.ended_at,
        "exit_code": slot.exit_code,
        "pid": slot.pid,
        "run_ids": list(slot.run_ids),
        "stdout": slot.stdout,
        "stderr": slot.stderr,
    }


def _slot_from_data(data: dict[str, Any]) -> Slot:
    return Slot(
        id=data["id"],
        arguments=tuple(data["arguments"]),
        label=data["label"],
        state=SlotState(data["state"]),
        started_at=data["started_at"],
        ended_at=data["ended_at"],
        exit_code=data["exit_code"],
        pid=data["pid"],
        run_ids=tuple(data["run_ids"]),
        stdout=data["stdout"],
        stderr=data["stderr"],
    )


def verdict_to_json(verdict: Verdict) -> str:
    document = {
        "result": verdict.result,
        "reasons": list(verdict.reasons),
        "metrics": verdict.metrics,
        "per_app": verdict.per_app,
        "decided_at": verdict.decided_at,
    }
    return json.dumps(document, indent=2) + "\n"


def verdict_from_json(text: str) -> Verdict:
    document = json.loads(text)
    return Verdict(
        result=document["result"],
        reasons=tuple(document["reasons"]),
        metrics=document["metrics"],
        per_app=document["per_app"],
        decided_at=document["decided_at"],
    )
