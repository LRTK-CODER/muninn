import hashlib
import itertools
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import ExitStack, closing
from dataclasses import dataclass
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Any

import pytest

from audit_fixtures import (
    ALL_REFS,
    ROUTER_REFS,
    candidate_verdict,
    hunter_candidate,
    hunter_entry,
    hunter_reply,
    ledger_of,
    needs_validation_record,
    new_unit_arguments,
    valid_ledger,
    valid_records,
)
from fake_codex import FakeCodex, Reply, fake_codex
from muninn.adapters.node_scripts import NodeSkillScripts
from muninn.core.results import AuditOutput
from muninn.core.skills import skill_path
from sample_prices import sample_prices_text

CHECKOUT = Path(__file__).resolve().parents[2]
MUNINN = Path(sys.executable).parent / "muninn"
PROJECT = "demo"
SKILL_FILE = "/skills/security-audit/SKILL.md"
FINGERPRINTS = ("src-handler-missing-check", "src-parser-size-hypothesis", "src-router-auth-bypass")
OUTPUT_FILES = [
    "REPORT.md",
    "architecture.md",
    "coverage-ledger.json",
    "findings.json",
    "run-metadata.json",
]
CRITIC = "final-clean coverage critic"
CLEAN_CRITIC = json.dumps(
    {"missing_units": [], "reassign_ids": [], "resolved_prior_leads": [], "stop": True}
)
MAIN_TOOLS = {
    "list_files", "read_file", "grep", "write_file", "edit_file", "validate_coverage_ledger",
    "validate_findings", "coverage_id", "sort_coverage_ledger", "spawn_subagent",
}  # fmt: skip
SUB_TOOLS = {"list_files", "read_file", "grep"}
LEDGER_TOOLS = {
    "ledger_overview", "add_units", "update_unit", "reassign_unit", "put_record", "remove_record",
    "apply_reply",
}  # fmt: skip
VERIFIER_TOOLS = {"verify_candidates", "verify_records"}
CRITIC_TOOLS = {"decline_gap"}
BOOKKEEPING_TOOLS = (
    (MAIN_TOOLS - {"sort_coverage_ledger"}) | LEDGER_TOOLS | VERIFIER_TOOLS | CRITIC_TOOLS
)
HUNTING_MINUTES = 0.1
LIMIT_SECONDS = HUNTING_MINUTES * 60
CANDIDATE_VERIFIER, RECORD_VERIFIER, LATE_HUNTER = (
    "candidate-verifier-1",
    "record-verifier-1",
    "hunter-2",
)
HUNTER, VERIFIER, FINAL = "hunter-1", "verifier-1", "final-1"
AGENT_TASK_END = (
    "- The tool `coverage_id` derives a unit's `coverage_id` from its `canonical_refs` by the "
    "skill's rule. The tool `sort_coverage_ledger` sorts /output/coverage-ledger.json by "
    "`coverage_id`.\n"
    "- You cannot run any other code. Do other bookkeeping by writing the files yourself.\n"
)
CORRECTION = "muninn checked the output folder after you stopped"
WORK = "muninn read the output folder after you stopped, and the audit is not finished"
REPORT = "# Audit report\n\nTwo units were checked.\n"
RESEARCH_PROMPT = "UNIT-1 check api_views/users.py for a missing authorization check."
GENERAL_PROMPT = "UNIT-2 look at config.py for secrets."
ATTACHED = {"path": "/target/api_views/users.py", "start_line": 2, "end_line": 4}
USAGE = {
    "input_tokens": 1000, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 50,
    "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 1050,
}  # fmt: skip
TARGET = {
    "app.py": "from api_views.users import users\n\n\ndef main():\n    return users()\n",
    "config.py": "SECRET = 'not-a-real-secret'\nDEBUG = True\n",
    "README.md": "A tiny demo service.\n",
    "api_views/users.py": (
        "import db\n"
        "@token_required  # café ✓  \n"
        "def users():\n"
        "\treturn db.all_users()\n"
        "\n"
        "def other():\n"
        "    pass\n"
    ),
}

INHERITED_ENV = ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE")
INCOMPLETE_REASON = "the audit stopped after the first wave"
OPEN_WORK_REASON = "validation was not run"

_ids = itertools.count(1)
Script = Callable[[dict[str, Any]], Reply]


@lru_cache(maxsize=1)
def audit_scripts() -> NodeSkillScripts:
    return NodeSkillScripts(skill_path("security-audit"))


def said(what: str, seen: object = None) -> str:
    return what if seen is None else f"{what}\n        seen: {str(seen)[:600]}"


def _reply(output: list[dict[str, Any]]) -> Reply:
    body = {
        "id": f"resp_e2e_{next(_ids)}",
        "object": "response",
        "created_at": 1,
        "status": "completed",
        "model": "gpt-fake",
        "output": output,
        "usage": USAGE,
    }
    return Reply(200, json.dumps(body).encode(), "application/json")


def text_reply(text: str) -> Reply:
    item = {
        "type": "message",
        "id": f"msg_e2e_{next(_ids)}",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }
    return _reply([item])


def calls_reply(calls: list[tuple[str, dict[str, Any]]]) -> Reply:
    items = []
    for name, args in calls:
        n = next(_ids)
        items.append(
            {
                "type": "function_call",
                "id": f"fc_e2e_{n}",
                "call_id": f"call_e2e_{n}",
                "name": name,
                "arguments": json.dumps(args),
                "status": "completed",
            }
        )
    return _reply(items)


def flat(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))


def system_text(payload: dict[str, Any]) -> str:
    if payload.get("instructions"):
        return str(payload["instructions"])
    return "".join(
        flat(i["content"]) for i in payload["input"] if i.get("role") in ("system", "developer")
    )


def messages(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [i for i in payload["input"] if i.get("role") not in ("system", "developer")]


def who(payload: dict[str, Any]) -> str:
    system = system_text(payload)
    if "main agent of a security audit" in system:
        return "main"
    return "research" if system.startswith("You are a research sub-agent") else "general"


def first_message(payload: dict[str, Any]) -> str:
    return flat(messages(payload)[0]["content"])


def is_critic(payload: dict[str, Any]) -> bool:
    return who(payload) == "research" and CRITIC in first_message(payload)


def tool_names(payload: dict[str, Any]) -> list[str]:
    return [str(t.get("name")) for t in payload.get("tools", [])]


def function_calls(payload: dict[str, Any]) -> int:
    return sum(i.get("type") == "function_call" for i in messages(payload))


def tool_results(payload: dict[str, Any]) -> dict[str, str]:
    return {
        str(i["call_id"]): str(i["output"])
        for i in messages(payload)
        if i.get("type") == "function_call_output"
    }


def call_id_of(payload: dict[str, Any], name: str, **match: Any) -> str:
    for i in messages(payload):
        is_call = i.get("type") == "function_call" and i["name"] == name
        if is_call and match.items() <= json.loads(i["arguments"]).items():
            return str(i["call_id"])
    return ""


def result_of(mains: list[dict[str, Any]], name: str, **match: Any) -> str:
    if not mains:
        return ""
    return tool_results(mains[-1]).get(call_id_of(mains[-1], name, **match), "")


def metadata_file(metadata: dict[str, Any] | None) -> dict[str, str]:
    return {} if metadata is None else {"run-metadata.json": json.dumps(metadata)}


def write_calls(files: dict[str, str]) -> list[tuple[str, dict[str, Any]]]:
    return [("write_file", {"path": f"/output/{n}", "content": c}) for n, c in files.items()]


def spawn_call(prompt: str, agent_id: str, **extra: Any) -> tuple[str, dict[str, Any]]:
    return (
        "spawn_subagent",
        {"role": "research", "prompt": prompt, "agent_id": agent_id, **extra},
    )


def auditor(
    metadata: dict[str, Any] | None,
    late_metadata: dict[str, Any] | None = None,
    *,
    late_agent: bool = False,
) -> Script:
    """A scripted main agent and two scripted sub-agents. `metadata` None leaves the file out, and
    `late_metadata` is then written after muninn's correction. With `late_agent` the research
    sub-agent is first started without an agent_id, so the ledger names an agent nobody started,
    and the main agent starts it with the agent_id after muninn's correction."""
    scripts = audit_scripts()
    files = {
        **metadata_file(metadata),
        "coverage-ledger.json": valid_ledger(scripts, FINGERPRINTS),
        "findings.json": json.dumps(valid_records()),
        "architecture.md": "# Architecture\n",
        "REPORT.md": REPORT,
    }
    research = {"role": "research", "prompt": RESEARCH_PROMPT, "attachments": [ATTACHED]}
    spawns: list[tuple[str, dict[str, Any]]] = [
        ("spawn_subagent", {**research, **({} if late_agent else {"agent_id": HUNTER})}),
        ("spawn_subagent", {"role": "general", "prompt": GENERAL_PROMPT}),
    ]
    phases: dict[str | None, list[tuple[str, dict[str, Any]]]] = {
        None: [("read_file", {"path": SKILL_FILE, "end_line": 5})],
        "read_file": spawns,
        "spawn_subagent": [("coverage_id", {"canonical_refs": ROUTER_REFS})],
        "coverage_id": write_calls(files),
        "write_file": [("sort_coverage_ledger", {})],
        "sort_coverage_ledger": [("validate_coverage_ledger", {}), ("validate_findings", {})],
    }

    def script(payload: dict[str, Any]) -> Reply:
        kind = who(payload)
        items = messages(payload)
        called = [i["name"] for i in items if i.get("type") == "function_call"]
        if kind == "research" and CRITIC in flat(items[0]["content"]):
            return text_reply(CLEAN_CRITIC)
        if kind == "research":
            if called:
                return text_reply("api_views/users.py users() has a token check.")
            return calls_reply([("read_file", {"path": "/target/app.py"})])
        if kind == "general":
            return text_reply("config.py holds a placeholder secret.")
        asked = [n for n, i in enumerate(items) if CORRECTION in flat(i.get("content", ""))]
        if asked:
            wrote = any(i.get("type") == "function_call" for i in items[asked[0] :])
            if late_agent and not wrote:
                return calls_reply([spawn_call("HUNT again", HUNTER)])
            if not wrote and late_metadata is not None:
                return calls_reply(write_calls({"run-metadata.json": json.dumps(late_metadata)}))
            return text_reply("The audit is corrected.")
        last = called[-1] if called else None
        return calls_reply(phases[last]) if last in phases else text_reply("The audit is finished.")

    return script


def open_work_auditor(reason: str, *, report_with_work: bool = True) -> Script:
    """A scripted main agent that ends as incomplete with one unit in progress and one candidate
    whose fingerprint has no record. After muninn's work message it writes the unit as covered and
    the record, and stops again. With `report_with_work` it writes REPORT.md again in that same
    reply. Without, it leaves the report alone and writes it only after a second work message."""
    scripts = audit_scripts()
    opened = {
        "run-metadata.json": json.dumps({"run_status": "incomplete", "incomplete_reason": reason}),
        "coverage-ledger.json": ledger_of(scripts, ["in_progress", "candidate"], FINGERPRINTS[:1]),
        "findings.json": "[]",
        "architecture.md": "# Architecture\n",
        "REPORT.md": REPORT,
    }
    closed = {
        "coverage-ledger.json": ledger_of(scripts, ["covered", "candidate"], FINGERPRINTS[:1]),
        "findings.json": json.dumps([needs_validation_record(FINGERPRINTS[0])]),
    }
    report = {"REPORT.md": REPORT + "\nOne lead needs validation.\n"}

    def script(payload: dict[str, Any]) -> Reply:
        kind = who(payload)
        items = messages(payload)
        if kind == "research" and CRITIC in flat(items[0]["content"]):
            return text_reply(CLEAN_CRITIC)
        if kind != "main":
            return text_reply("config.py holds a placeholder secret.")
        called = [i["name"] for i in items if i.get("type") == "function_call"]
        asked = [n for n, i in enumerate(items) if WORK in flat(i.get("content", ""))]
        if asked:
            if any(i.get("type") == "function_call" for i in items[asked[-1] :]):
                return text_reply("The open work is closed.")
            if len(asked) > 1:
                return calls_reply(write_calls(report))
            return calls_reply(write_calls({**closed, **report} if report_with_work else closed))
        if not called:
            general = {"role": "general", "prompt": GENERAL_PROMPT, "agent_id": HUNTER}
            return calls_reply([("spawn_subagent", general)])
        if called[-1] == "spawn_subagent":
            return calls_reply(write_calls(opened))
        return text_reply("The audit stops here.")

    return script


def bookkeeping_auditor(home: Path, seen: dict[str, Any]) -> Script:
    """A scripted main agent for `bookkeeping: muninn`: it tries write_file on the ledger, seeds
    three units, starts a hunter with all three, a candidate verifier and a record verifier,
    applies the last two replies, writes the three other files and stops. The sub-agents answer
    by the first word of their prompt. When the hunter runs, `seen["during"]` takes the ledger of
    the running run, found as the one ledger in `home` that was not there before."""
    scripts = audit_scripts()

    def ledgers() -> set[Path]:
        return set((home / "projects").glob("*/runs/*/nodes/audit/output/coverage-ledger.json"))

    known = ledgers()
    ids = [scripts.coverage_id(refs) for refs in ALL_REFS]
    entries = [
        hunter_entry(ids[0], "candidate", (FINGERPRINTS[0],)),
        hunter_entry(ids[1]),
        hunter_entry(ids[2]),
    ]
    verdict = candidate_verdict("needs_validation", needs_validation_record(FINGERPRINTS[0]))
    replies = {
        "HUNT": json.dumps(hunter_reply(entries, [hunter_candidate(FINGERPRINTS[0])])),
        "VERIFY-CANDIDATE": json.dumps(verdict),
        "VERIFY-RECORD": json.dumps({"decision": "verified", "fingerprint": FINGERPRINTS[0]}),
    }
    files = {
        "architecture.md": "# Architecture\n",
        "run-metadata.json": json.dumps({"run_status": "complete"}),
        "REPORT.md": REPORT,
    }
    turns: list[list[tuple[str, dict[str, Any]]]] = [
        [("read_file", {"path": SKILL_FILE, "end_line": 5})],
        [("write_file", {"path": "/output/coverage-ledger.json", "content": "[]"})],
        [("add_units", {"units": [new_unit_arguments(refs) for refs in ALL_REFS]})],
        [spawn_call("HUNT the three units.", HUNTER, units=["u1", "u2", "u3"])],
        [spawn_call("VERIFY-CANDIDATE src-handler-missing-check.", VERIFIER)],
        [("apply_reply", {"agent_id": VERIFIER})],
        [spawn_call("VERIFY-RECORD src-handler-missing-check.", FINAL)],
        [("apply_reply", {"agent_id": FINAL})],
        write_calls(files),
    ]
    starts = list(itertools.accumulate((len(turn) for turn in turns), initial=0))

    def script(payload: dict[str, Any]) -> Reply:
        items = messages(payload)
        if who(payload) != "main":
            first = flat(items[0]["content"])
            if CRITIC in first:
                return text_reply(CLEAN_CRITIC)
            word = first.split()[0]
            if word == "HUNT":
                [ledger] = ledgers() - known
                units = json.loads(ledger.read_text(encoding="utf-8"))
                seen["during"] = {u["coverage_id"]: (u["status"], u["agent_id"]) for u in units}
            return text_reply(replies[word])
        called = function_calls(payload)
        if called in starts[:-1]:
            return calls_reply(turns[starts.index(called)])
        return text_reply("The audit is finished.")

    return script


def hunting_limit_auditor() -> Script:
    """A scripted main agent for `bookkeeping: muninn` with a hunting time: it seeds three units,
    starts a hunter for the first one, waits until the limit has passed, tries a hunter for the
    second unit, starts the candidate verifier and the record verifier with one tool call each,
    writes the three other files and stops. The sub-agents answer by the first word of their
    prompt, and a word that this script does not expect gets an empty object.

    The wait counts from the first request this script sees. muninn's clock started before that
    request, so a wait of the whole limit is enough however slow the machine is, and the limit is
    long enough that the first hunter starts before it on a busy machine."""
    first = audit_scripts().coverage_id(ALL_REFS[0])
    verdict = candidate_verdict("needs_validation", needs_validation_record(FINGERPRINTS[0]))
    hunt = hunter_reply(
        [hunter_entry(first, "candidate", (FINGERPRINTS[0],))], [hunter_candidate(FINGERPRINTS[0])]
    )
    replies = {
        "HUNT": json.dumps(hunt),
        "VERIFY-CANDIDATE": json.dumps(verdict),
        "VERIFY-RECORD": json.dumps({"decision": "verified", "fingerprint": FINGERPRINTS[0]}),
    }
    files = {
        "architecture.md": "# Architecture\n",
        "run-metadata.json": json.dumps({"run_status": "complete"}),
        "REPORT.md": REPORT,
    }
    turns: list[list[tuple[str, dict[str, Any]]]] = [
        [("read_file", {"path": SKILL_FILE, "end_line": 5})],
        [("add_units", {"units": [new_unit_arguments(refs) for refs in ALL_REFS]})],
        [spawn_call("HUNT the first unit.", HUNTER, units=["u1"])],
        [spawn_call("HUNT-SECOND the second unit.", LATE_HUNTER, units=["u2"])],
        [("verify_candidates", {"prompt": "VERIFY-CANDIDATE check the candidate."})],
        [("verify_records", {"prompt": "VERIFY-RECORD check the record."})],
        write_calls(files),
    ]
    starts = list(itertools.accumulate((len(turn) for turn in turns), initial=0))
    first_request: list[float] = []

    def script(payload: dict[str, Any]) -> Reply:
        if not first_request:
            first_request.append(time.monotonic())
        items = messages(payload)
        if who(payload) != "main":
            word = flat(items[0]["content"])
            return text_reply(
                CLEAN_CRITIC if CRITIC in word else replies.get(word.split()[0], "{}")
            )
        called = function_calls(payload)
        if called == starts[3]:
            time.sleep(max(0.0, first_request[0] + LIMIT_SECONDS + 0.2 - time.monotonic()))
        if called in starts[:-1]:
            return calls_reply(turns[starts.index(called)])
        return text_reply("The audit is finished.")

    return script


def tree(folder: Path) -> dict[str, bytes]:
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def digest(folder: Path) -> str:
    h = hashlib.sha256()
    for name, body in tree(folder).items():
        h.update(name.encode() + b"\0" + hashlib.sha256(body).digest())
    return h.hexdigest()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def sql(home: Path, query: str) -> list[Any]:
    with closing(sqlite3.connect(home / "muninn.db")) as conn:
        return conn.execute(query).fetchall()


@dataclass(frozen=True)
class Ran:
    code: int
    stdout: str
    stderr: str
    calls: int

    @property
    def first_line(self) -> str:
        return (self.stdout.splitlines() or [""])[0]

    @property
    def said(self) -> str:
        return " ".join((self.stdout + self.stderr).split())


class Scratch:
    """A scratch home with its own target folder, its own fake of the model and one project."""

    def __init__(self, root: Path, fake: FakeCodex) -> None:
        self.root, self.fake = root, fake
        self.home = root / "home"
        self.source = root / "target"
        assert self.home.resolve().is_relative_to(root.resolve()), self.home
        assert self.home.resolve() != (Path.home() / ".muninn").resolve(), self.home
        inherited = {k: os.environ[k] for k in INHERITED_ENV if k in os.environ}
        self.env = {
            **inherited,
            "MUNINN_HOME": str(self.home),
            "OPENAI_API_KEY": "made-up-key",
            "OPENAI_BASE_URL": f"http://127.0.0.1:{fake.port}/v1",
            "COLUMNS": "150",
        }
        for name, body in TARGET.items():
            (self.source / name).parent.mkdir(parents=True, exist_ok=True)
            (self.source / name).write_bytes(body.encode())
        self.source_before = digest(self.source)

    def run(self, *args: str, env: dict[str, str] | None = None) -> Ran:
        before = len(self.fake.requests)
        done = subprocess.run(  # noqa: S603
            [str(MUNINN), *args],
            cwd=self.root,
            env=env or self.env,
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=300,
        )
        return Ran(done.returncode, done.stdout, done.stderr, len(self.fake.requests) - before)

    def start(self, *extra: str, script: Script, flow: Path) -> "Started":
        self.fake.script = script
        done = self.run("run", "start", PROJECT, "--flow", str(flow), *extra)
        found = re.match(r"Run (\S+): (\w+)", done.stdout)
        return Started(self, done, found.group(1) if found else None)

    def conversation(self, folder: Path) -> list[dict[str, Any]]:
        lines = (folder / "conversation.jsonl").read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]


@dataclass
class Started:
    """A `muninn run start` that has finished, with what a user can read of it afterwards."""

    scratch: Scratch
    done: Ran
    run_id: str | None

    @cached_property
    def id(self) -> str:
        if self.run_id is None:
            pytest.fail(f"run start printed no run id: {self.done.stdout[:300]!r}")
        return self.run_id

    @cached_property
    def node(self) -> Path:
        [found] = (self.scratch.home / "projects").glob(f"*/runs/{self.id}/nodes/audit")
        return found

    @cached_property
    def saved(self) -> dict[str, Any]:
        path = self.node / "result.json"
        return read_json(path) if path.is_file() else {}

    @cached_property
    def output(self) -> AuditOutput | None:
        if self.saved.get("schema") != "audit-output/1":
            return None
        return AuditOutput.from_json(self.saved)

    @cached_property
    def show(self) -> Ran:
        return self.scratch.run("run", "show", self.id)

    @property
    def requests(self) -> list[dict[str, Any]]:
        return self.scratch.fake.payloads()

    @cached_property
    def muninn_messages(self) -> list[str]:
        sent = self.scratch.conversation(self.node)
        return [str(m["content"]) for m in sent if m["role"] == "muninn"][1:]

    @cached_property
    def subagent_records(self) -> dict[str, dict[str, Any]]:
        return {f.parent.name: read_json(f) for f in (self.node / "subagents").glob("*/agent.json")}

    @property
    def folder(self) -> Path:
        return self.node / "output"

    @property
    def passed(self) -> bool:
        out = self.output
        return bool(
            out is not None
            and out.ledger is not None
            and out.ledger.passed
            and out.findings is not None
            and out.findings.passed
        )

    @property
    def succeeded(self) -> bool:
        return self.done.code == 0 and self.done.first_line.endswith(": succeeded")


@dataclass(frozen=True)
class Split:
    mains: list[dict[str, Any]]
    critics: list[dict[str, Any]]
    subs: list[dict[str, Any]]


def split(requests: list[dict[str, Any]]) -> Split:
    mains = [p for p in requests if who(p) == "main"]
    others = [p for p in requests if who(p) != "main"]
    critics = [p for p in others if CRITIC in first_message(p)]
    return Split(mains, critics, [p for p in others if p not in critics])


def order_of(requests: list[dict[str, Any]]) -> list[str]:
    def kind(payload: dict[str, Any]) -> str:
        if is_critic(payload):
            return "critic"
        if who(payload) == "main" and WORK in flat(messages(payload)[-1].get("content", "")):
            return "work"
        return who(payload)

    return [kind(p) for p in requests]


@dataclass(frozen=True)
class Flows:
    bundled: Path
    agent: Path
    hunting: Path
    task: str


@dataclass(frozen=True)
class CheckoutBefore:
    git_status: str
    skill_digest: str


@dataclass(frozen=True)
class NoNode:
    done: Ran
    requests: int
    runs_before: int
    runs_after: int


@dataclass
class Bookkeeping:
    started: Started
    seen: dict[str, Any]


def git_status() -> str:
    done = subprocess.run(
        ["git", "status", "--porcelain"],  # noqa: S607
        cwd=CHECKOUT,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout


class Pool:
    def __init__(self, base: Path, before: CheckoutBefore, flows: Flows) -> None:
        self.base, self.before, self.flows = base, before, flows
        self.stack = ExitStack()
        self.scratches: list[Scratch] = []

    def new(self, name: str) -> Scratch:
        fake = self.stack.enter_context(fake_codex())
        scratch = Scratch(self.base / name, fake)
        (scratch.home / "prices").mkdir(parents=True)
        (scratch.home / "prices" / "litellm.json").write_text(
            sample_prices_text(), encoding="utf-8"
        )
        created = scratch.run("project", "create", PROJECT, "--source", str(scratch.source))
        assert created.code == 0, created.said
        self.scratches.append(scratch)
        return scratch
