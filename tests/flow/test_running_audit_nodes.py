import functools
import itertools
import json
import os
import shutil
import threading
import time
import warnings
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import openai
import pytest
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langgraph.checkpoint.base import BaseCheckpointSaver

from audit_fixtures import (
    ALL_REFS,
    UNIT_REFS,
    confirmed_record,
    hunter_entry,
    hunter_reply,
    ledger_of,
    needs_validation_record,
    new_unit_arguments,
    reassigned_ledger,
    rejected_record,
    valid_ledger,
    valid_records,
)
from fakes import Request, ScriptedChatModel, chat_for, provider_for, text
from folder_cases import (
    SECOND_TURN,
    SUBAGENT_CASES,
    first_turn,
    judged,
    list_with_unencodable_name,
    plant_output,
    snapshot,
    stray_paths,
    write_outside,
    write_target,
)
from muninn.adapters.agent_engine import LangChainAgentEngine
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.node_scripts import NodeSkillScripts
from muninn.adapters.run_store import LocalRunStore
from muninn.adapters.source_snapshot import snapshot_source
from muninn.core import skills
from muninn.core.audit import NOT_RUN, ScriptRun
from muninn.core.errors import (
    FlowLoadError,
    ModelCallError,
    ModelUnavailableError,
    RunNotResumableError,
    ToolUnavailableError,
    UsageLimitError,
)
from muninn.core.flow import Flow
from muninn.core.models import Billing, NodeRun, NodeStatus, Project, Run, RunStatus, SubagentStatus
from muninn.core.pricing import Price, Rates
from muninn.core.results import AuditOutput
from muninn.core.skills import skill_digest, skill_path
from muninn.core.usage import Usage, UsageWindow
from muninn.flow.audit import (
    BOOKKEEPING_NOTICE,
    INCOMPLETE_REASON,
    MAIN_INSTRUCTIONS,
    ROLE_WORK,
    RUN_FACTS,
    SUBAGENT_INSTRUCTIONS,
)
from muninn.flow.folders import MAX_ATTACHED_CHARACTERS, Folders
from muninn.flow.ports import (
    AgentSpec,
    ModelProvider,
    NodeProgress,
    RunEvent,
    RunObserver,
    SkillScripts,
    ignore_events,
)
from muninn.flow.runner import Engine

TASK = "Run a full audit of /target with the standard profile."
SKILL = "/skills/security-audit"
PRICES = {
    "scripted": Price(Rates(input=0.001, cached_input=0.001, output=0.002)),
    "scripted-sub": Price(Rates(input=0.01, cached_input=0.01, output=0.02)),
}
FINGERPRINTS = ("src-handler-missing-check", "src-parser-size-hypothesis", "src-router-auth-bypass")
READ_TOOLS = ("list_files", "read_file", "grep")
SCRIPT_TOOLS = (
    "validate_coverage_ledger",
    "validate_findings",
    "coverage_id",
    "sort_coverage_ledger",
)
MAIN_TOOLS = (*READ_TOOLS, "write_file", "edit_file", *SCRIPT_TOOLS, "spawn_subagent")
KEPT = 2
ARCHITECTURE = "# Architecture\n\nA small API: a router, a store and a parser.\n"
REPORT_TEXT = "# Audit report\n\nThree records and no confirmed finding.\n"
STALE_LINE = (
    "- /output/REPORT.md was written before the records or the state of a unit last changed."
)
MISSING_LINE = "- /output/REPORT.md is missing."
REPORTS_STEP = (
    "- Bring REPORT.md, FINDINGS-DETAIL.md and NEEDS-VALIDATION.md in /output in line with the "
    "final records and ledger, as the skill's Phase 6 says."
)
REPORT_PROMPT = "REPORT"
HUNTER = "hunter-1"
HUNTER_PROMPT = "HUNT the ledger units"
REPORT_NODE = {"id": "report", "kind": "agent", "prompt": REPORT_PROMPT, "output": "findings"}

_call_ids = itertools.count()

type Turn = Callable[[Sequence[BaseMessage]], AIMessage]


def calls(*pairs: tuple[str, dict[str, Any]]) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {"id": f"call-{next(_call_ids)}", "name": name, "args": args} for name, args in pairs
        ],
        usage_metadata={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
    )


def spawn(prompt: str, role: str = "research", **extra: Any) -> tuple[str, dict[str, Any]]:
    return ("spawn_subagent", {"role": role, "prompt": prompt, **extra})


def kind_of(messages: Sequence[BaseMessage]) -> str:
    first = messages[0]
    if not isinstance(first, SystemMessage):
        return "summary"
    if first.text.startswith("You are the main agent"):
        return "main"
    if first.text == REPORT_PROMPT:
        return "report"
    return "research" if "research sub-agent" in first.text else "general"


def tool_outputs(messages: Sequence[BaseMessage]) -> list[ToolMessage]:
    return [message for message in messages if isinstance(message, ToolMessage)]


def sub_answer(messages: Sequence[BaseMessage]) -> AIMessage:
    return text(f"answer to {messages[1].text.splitlines()[0]}")


CRITIC_MARKER = "final-clean coverage critic"


def is_critic(messages: Sequence[BaseMessage]) -> bool:
    return CRITIC_MARKER in messages[1].text


@dataclass
class Script:
    """The scripted replies: one turn for each main agent call, one function for sub-agents.

    `critic` holds one reply, or one error to raise, for each call of the final coverage critic."""

    main: list[Turn] = field(default_factory=list)
    sub: Turn = sub_answer
    critic: list[str | Exception] = field(default_factory=list)
    main_calls: int = 0
    critic_calls: int = 0
    before_main: Callable[[], None] | None = None

    def respond(self, messages: Sequence[BaseMessage]) -> AIMessage:
        match kind_of(messages):
            case "summary":
                return text("SUMMARY of the audit so far")
            case "report":
                return text("noted")
            case "main":
                if self.before_main is not None:
                    self.before_main()
                turn = self.main[self.main_calls] if self.main_calls < len(self.main) else None
                self.main_calls += 1
                return text("done") if turn is None else turn(messages)
            case "research" if is_critic(messages):
                reply = self.critic[self.critic_calls]
                self.critic_calls += 1
                if isinstance(reply, Exception):
                    raise reply
                return text(reply)
            case _:
                return self.sub(messages)


@dataclass
class Env:
    store: LocalRunStore
    project: Project
    saver: BaseCheckpointSaver[Any]
    skill: Path
    outside: Path
    source: Path
    script: Script
    model: ScriptedChatModel
    sleeps: list[float] = field(default_factory=list)

    def engine(
        self,
        budget: float | None = None,
        summary_trigger_tokens: int | None = None,
        observer: RunObserver = ignore_events,
        provider: ModelProvider | None = None,
        scripts: Callable[[Path], SkillScripts] = NodeSkillScripts,
    ) -> Engine:
        agent_engine = (
            LangChainAgentEngine(sleep=self.sleeps.append)
            if summary_trigger_tokens is None
            else LangChainAgentEngine(
                summary_trigger_tokens, summary_kept_messages=KEPT, sleep=self.sleeps.append
            )
        )
        return Engine(
            self.store,
            provider or provider_for(self.model),
            self.saver,
            prices=PRICES,
            budget=budget,
            observer=observer,
            agent_engine=agent_engine,
            skill_scripts=scripts,
        )

    def flow(
        self,
        max_subagents: int = 4,
        digest: str | None = None,
        *after: dict[str, Any],
        subagent_model: str | None = None,
        critic_rounds: int = 0,
        bookkeeping: str | None = None,
    ) -> Flow:
        node = {
            "id": "audit",
            "kind": "audit",
            "model": "codex:scripted",
            "skill": {"name": "security-audit", "digest": digest or skill_digest(self.skill)},
            "task": TASK,
            "max_subagents": max_subagents,
        }
        if subagent_model is not None:
            node["subagent_model"] = subagent_model
        if critic_rounds:
            node["critic_rounds"] = critic_rounds
        if bookkeeping is not None:
            node["bookkeeping"] = bookkeeping
        return Flow.model_validate(
            {"name": "audit", "model": "codex:scripted", "nodes": [node, *after]}
        )

    def start(
        self,
        max_subagents: int = 4,
        subagent_model: str | None = None,
        critic_rounds: int = 0,
        bookkeeping: str | None = None,
        **engine: Any,
    ) -> Run:
        flow = self.flow(
            max_subagents,
            subagent_model=subagent_model,
            critic_rounds=critic_rounds,
            bookkeeping=bookkeeping,
        )
        return self.engine(**engine).start(self.project, flow)

    def requests(self, *kinds: str) -> list[Request]:
        return [request for request in self.model.requests if kind_of(request.messages) in kinds]

    def node(self, run: Run) -> NodeRun:
        [row] = self.store.list_node_runs(run.id)
        return row

    def running_output(self) -> Path:
        output = self.store.node_output(self.store.list_runs()[-1].id, "audit")
        assert output is not None
        return output

    def watched(self) -> dict[str, str]:
        return snapshot(self.source, self.store.source_dir("demo"), self.skill, self.outside)


@pytest.fixture
def env(muninn_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    bundled = tmp_path / "bundled-skills"
    shutil.copytree(skill_path("security-audit"), bundled / "security-audit")
    monkeypatch.setattr(skills, "BUNDLED_SKILLS", bundled)
    outside = write_outside(tmp_path / "outside")
    source = write_target(tmp_path / "source", outside)
    store = LocalRunStore(muninn_home)
    project = Project(
        name="demo",
        source=str(source),
        source_snapshot=snapshot_source(source, store.source_dir("demo")),
        created_at=datetime.now(UTC),
    )
    store.add_project(project)
    script = Script()
    script.before_main = distinct_report_times(store)
    model = ScriptedChatModel(respond=script.respond, answer=unused)
    with open_checkpointer(muninn_home) as saver:
        yield Env(store, project, saver, bundled / "security-audit", outside, source, script, model)


def distinct_report_times(store: LocalRunStore) -> Callable[[], None]:
    """A hook that runs before each main call and gives a REPORT.md that was written since the last
    call a modification time of its own, so that two writes made within one clock tick of a coarse
    file system still differ for muninn."""
    seen: dict[Path, tuple[int, int]] = {}
    ticks = itertools.count(1)
    base = time.time_ns() + 3600 * 10**9

    def settle() -> None:
        runs = store.list_runs()
        output = store.node_output(runs[-1].id, "audit") if runs else None
        if output is None:
            return
        report = output / "REPORT.md"
        try:
            info = report.lstat()
        except OSError:
            return
        if seen.get(report) == (info.st_mtime_ns, info.st_size):
            return
        when = base + next(ticks) * 10**9
        os.utime(report, ns=(when, when))
        seen[report] = (when, info.st_size)

    return settle


def unused(messages: Sequence[BaseMessage]) -> dict[str, Any]:
    raise AssertionError("an audit node asks for no structured answer")


def valid_output_writes(*, hunter: bool = True) -> AIMessage:
    return output_writes(valid_records(), hunter=hunter)


def output_writes(
    records: list[dict[str, Any]],
    metadata: str = '{"run_status": "complete"}',
    *,
    architecture: bool = False,
    architecture_text: str = ARCHITECTURE,
    report: bool | None = None,
    ledger: str | None = None,
    hunter: bool = True,
) -> AIMessage:
    scripts = NodeSkillScripts(skill_path("security-audit"))
    writes = [
        (
            "write_file",
            {
                "path": "/output/coverage-ledger.json",
                "content": valid_ledger(scripts, FINGERPRINTS) if ledger is None else ledger,
            },
        ),
        ("write_file", {"path": "/output/findings.json", "content": json.dumps(records)}),
        ("write_file", {"path": "/output/run-metadata.json", "content": metadata}),
    ]
    if architecture:
        writes.append(
            ("write_file", {"path": "/output/architecture.md", "content": architecture_text})
        )
    if architecture if report is None else report:
        writes.append(("write_file", {"path": "/output/REPORT.md", "content": REPORT_TEXT}))
    if hunter:
        writes.append(spawn(HUNTER_PROMPT, agent_id=HUNTER))
    return calls(*writes)


def three_spawns(messages: Sequence[BaseMessage]) -> AIMessage:
    return calls(
        spawn("UNIT-1 check the router", agent_id=HUNTER),
        spawn("UNIT-2 check the store", role="general"),
        spawn("UNIT-3 check the parser"),
    )


def test_an_audit_run_succeeds_with_the_counts_of_its_output(env: Env) -> None:
    env.script.main = [three_spawns, lambda messages: valid_output_writes(hunter=False)]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    result = AuditOutput.from_json(saved)
    assert result.schema_id() == "audit-output/1"
    assert (result.run_status, result.incomplete_reason, result.subagents) == ("complete", None, 3)
    assert result.records == {"confirmed": 0, "needs_validation": 2, "rejected": 1}
    assert result.ledger is not None
    assert result.ledger.passed
    assert result.findings is not None
    assert result.findings.passed
    assert result.files == ["coverage-ledger.json", "findings.json", "run-metadata.json"]
    assert env.node(run).kind == "audit"


def test_three_sub_agents_of_one_turn_answer_in_the_next_main_call(env: Env) -> None:
    env.script.main = [three_spawns]

    env.start()

    second = env.requests("main")[1]
    assert [output.text for output in tool_outputs(second.messages)] == [
        "answer to UNIT-1 check the router",
        "answer to UNIT-2 check the store",
        "answer to UNIT-3 check the parser",
    ]
    assert len(env.requests("research", "general")) == 3


def first_to_quiet_leaves_first(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Hold the first two threads that tell `warnings` to ignore something after the returned
    function is called: the first waits until the second has done the same, and the second then
    waits while the first goes on. `warnings.catch_warnings` saves and restores the filters of the
    whole process, so the first thread to leave such a block ends the quiet of the other."""
    armed = threading.Event()
    second_is_inside = threading.Event()
    lock = threading.Lock()
    inside: list[int] = []

    def hold() -> None:
        thread = threading.get_ident()
        with lock:
            if not armed.is_set() or thread in inside or len(inside) == 2:
                return
            inside.append(thread)
            first = len(inside) == 1
        if first:
            second_is_inside.wait(2)
        else:
            second_is_inside.set()
            time.sleep(0.2)

    def held(real: Callable[..., None]) -> Callable[..., None]:
        def quiet(action: str, *args: Any, **kwargs: Any) -> None:
            real(action, *args, **kwargs)
            if action == "ignore":
                hold()

        return quiet

    monkeypatch.setattr(warnings, "simplefilter", held(warnings.simplefilter))
    monkeypatch.setattr(warnings, "filterwarnings", held(warnings.filterwarnings))
    return armed.set


def test_two_sub_agents_of_one_turn_both_answer_when_the_first_to_quiet_a_warning_leaves_first(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    arm = first_to_quiet_leaves_first(monkeypatch)

    def two_spawns(messages: Sequence[BaseMessage]) -> AIMessage:
        arm()
        return calls(spawn("UNIT-1 check the router"), spawn("UNIT-2 check the store"))

    env.script.main = [two_spawns]

    run = env.start()

    mains = env.requests("main")
    assert len(mains) > 1, run.stop_reason
    assert [output.text for output in tool_outputs(mains[1].messages)] == [
        "answer to UNIT-1 check the router",
        "answer to UNIT-2 check the store",
    ]


def test_the_main_conversation_is_recorded_each_message_once_in_order(env: Env) -> None:
    env.script.main = [three_spawns, lambda messages: valid_output_writes(hunter=False)]

    run = env.start()

    lines = env.store.read_messages(run.id, "audit")
    instructions = MAIN_INSTRUCTIONS.format(skill=SKILL, limit=4)
    assert [line["role"] for line in lines] == [
        "system",
        "muninn",
        "assistant",
        *["tool"] * 3,
        "assistant",
        *["tool"] * 3,
        "assistant",
    ]
    assert [lines[0]["content"], lines[1]["content"], lines[-1]["content"]] == [
        instructions,
        first_message(run),
        "done",
    ]
    assert [len(line.get("tool_calls", [])) for line in lines if line["role"] == "assistant"] == [
        3,
        3,
        0,
    ]
    asked = {call["id"]: call["args"]["prompt"] for call in lines[2]["tool_calls"]}
    assert {line["tool_call_id"]: line["content"] for line in lines[3:6]} == {
        call_id: f"answer to {prompt}" for call_id, prompt in asked.items()
    }
    assert env.node(run).tool_calls == 6


def test_the_tokens_and_cost_of_the_node_count_every_model_call(env: Env) -> None:
    env.script.main = [
        three_spawns,
        lambda messages: calls(("read_file", {"path": "/target/app.py"})),
        lambda messages: calls(("read_file", {"path": "/target/db.py"})),
        lambda messages: valid_output_writes(),
    ]

    run = env.start(summary_trigger_tokens=1)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert env.requests("summary"), "the summarizer ran"
    assert env.requests("research", "general")
    replies = [request.reply.usage_metadata for request in env.model.requests]
    assert all(usage is not None for usage in replies)
    spent_in = sum(usage["input_tokens"] for usage in replies if usage)
    spent_out = sum(usage["output_tokens"] for usage in replies if usage)
    node = env.node(run)
    assert (node.input_tokens, node.output_tokens) == (spent_in, spent_out)
    assert node.cost_usd == pytest.approx(spent_in * 0.001 + spent_out * 0.002)
    roles = [line["role"] for line in env.store.read_messages(run.id, "audit")]
    assert "summary" in roles
    assert roles.count("assistant") == len(env.requests("main"))


def test_the_summary_replaces_older_messages_but_not_the_task_in_later_main_calls(env: Env) -> None:
    env.script.main = [
        lambda messages: calls(("read_file", {"path": "/target/app.py"})),
        lambda messages: calls(("read_file", {"path": "/target/db.py"})),
        lambda messages: calls(("read_file", {"path": "/target/README.md"})),
    ]

    run = env.start(summary_trigger_tokens=1)

    last = [str(message.text) for message in env.requests("main")[-1].messages]
    [summary] = [at for at, text in enumerate(last) if "SUMMARY of the audit so far" in text]
    assert last.count(first_message(run)) == 1
    assert last.index(first_message(run)) < summary
    assert len(last) <= 3 + KEPT
    lines = env.store.read_messages(run.id, "audit")
    assert [line["content"] for line in lines].count(first_message(run)) == 1


def test_each_agent_gets_exactly_muninns_tools_and_instructions(env: Env) -> None:
    env.script.main = [
        lambda messages: calls(spawn("UNIT-1 research"), spawn("UNIT-2 general", role="general"))
    ]

    env.start(max_subagents=3)

    main = env.requests("main")
    research, general = env.requests("research"), env.requests("general")
    assert main
    assert research
    assert general
    assert {request.tools for request in main} == {MAIN_TOOLS}
    assert {request.tools for request in [*research, *general]} == {READ_TOOLS}
    for requests, instructions in [
        (main, MAIN_INSTRUCTIONS.format(skill=SKILL, limit=3)),
        (
            research,
            SUBAGENT_INSTRUCTIONS.format(role="research", work=ROLE_WORK["research"], skill=SKILL),
        ),
        (
            general,
            SUBAGENT_INSTRUCTIONS.format(role="general", work=ROLE_WORK["general"], skill=SKILL),
        ),
    ]:
        for request in requests:
            system = [m for m in request.messages if isinstance(m, SystemMessage)]
            assert [m.text for m in system] == [instructions]
            assert request.messages[0] is system[0]
    assert research[0].messages[1].text == "UNIT-1 research"


def test_the_main_agent_runs_the_skill_scripts_through_its_tools(env: Env) -> None:
    ledger_refs = {
        "surface": "src/router.ts#POST /users/:id",
        "boundary": "src/authz.ts#requireOwner",
        "subsystem": "packages/api",
        "attack_class": "ATTACK-CLASSES.md#Access control",
    }
    env.script.main = [
        lambda messages: valid_output_writes(),
        lambda messages: calls(
            ("validate_coverage_ledger", {}),
            ("validate_findings", {}),
            ("coverage_id", {"canonical_refs": ledger_refs}),
            ("sort_coverage_ledger", {}),
        ),
    ]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    ledger, findings, identifier, sorted_reply = [
        output.text for output in tool_outputs(env.requests("main")[2].messages)[-4:]
    ]
    assert ledger.startswith("exit code 0\n")
    assert "PASS: 3 coverage units valid" in ledger
    assert findings.startswith("exit code 0\n")
    assert identifier == NodeSkillScripts(env.skill).coverage_id(ledger_refs)
    assert sorted_reply == "sorted 3 coverage units in /output/coverage-ledger.json"


def test_a_script_that_cannot_run_during_the_node_fails_it(env: Env) -> None:
    class Stopped(NodeSkillScripts):
        def sorted_ledger(self, ledger_json: str) -> str:
            raise ToolUnavailableError("Node.js stopped answering")

    env.script.main = [
        lambda messages: valid_output_writes(),
        lambda messages: calls(("sort_coverage_ledger", {})),
    ]

    run = env.engine(scripts=Stopped).start(env.project, env.flow())

    assert run.status is RunStatus.FAILED
    assert env.node(run).status is NodeStatus.FAILED
    assert env.node(run).error == "Node.js stopped answering"


def test_attachments_reach_the_sub_agent_byte_for_byte(env: Env) -> None:
    source = env.store.source_dir("demo")
    (source / "mixed.txt").write_bytes(b"one\r\ntwo\nthree\r\nfour")
    env.script.main = [
        lambda messages: calls(
            spawn(
                "UNIT-1 read these",
                attachments=[
                    {"path": "/target/mixed.txt"},
                    {"path": "/target/mixed.txt", "start_line": 2, "end_line": 3},
                    {"path": f"{SKILL}/SKILL.md", "end_line": 1},
                ],
            )
        )
    ]

    env.start()

    [first] = env.requests("research")
    skill_line = (env.skill / "SKILL.md").read_text(encoding="utf-8").splitlines(keepends=True)[0]
    assert first.messages[1].text == (
        "UNIT-1 read these"
        '\n\n<attached path="/target/mixed.txt">\none\r\ntwo\nthree\r\nfour\n</attached>'
        '\n\n<attached path="/target/mixed.txt" lines="2-3">\ntwo\nthree\r\n\n</attached>'
        f'\n\n<attached path="{SKILL}/SKILL.md" lines="1-1">\n{skill_line}\n</attached>'
    )


def test_a_bad_attachment_starts_no_sub_agent(env: Env) -> None:
    env.script.main = [
        lambda messages: calls(
            spawn("UNIT-1", attachments=[{"path": "/target/link_out"}]),
            spawn("UNIT-2", attachments=[{"path": "/target/app.py", "start_line": 9}]),
            spawn("UNIT-3", attachments=[{"path": "/target/nope.py"}]),
        )
    ]

    run = env.start()

    assert env.requests("research", "general") == []
    replies = [output.text for output in tool_outputs(env.requests("main")[1].messages)]
    assert all(reply.startswith("error: no sub-agent started") for reply in replies)
    assert "OUTSIDE-SECRET" not in "".join(replies)
    assert run.status is RunStatus.FAILED


def main_replies(env: Env) -> list[str]:
    return [output.text for output in tool_outputs(env.requests("main")[1].messages)]


def test_a_range_past_the_end_of_a_file_starts_the_sub_agent_and_tells_the_main_agent(
    env: Env,
) -> None:
    (env.store.source_dir("demo") / "Dockerfile").write_bytes(b"FROM x\nRUN y\n")
    env.script.main = [
        lambda messages: calls(
            spawn(
                "UNIT-1",
                attachments=[{"path": "/target/Dockerfile", "start_line": 1, "end_line": 100}],
            ),
            spawn("UNIT-2", attachments=[{"path": "/target/Dockerfile", "end_line": 2}]),
        ),
        lambda messages: valid_output_writes(),
    ]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    prompts = {
        request.messages[1].text.splitlines()[0]: request for request in env.requests("research")
    }
    assert prompts["UNIT-1"].messages[1].text == (
        'UNIT-1\n\n<attached path="/target/Dockerfile" lines="1-2">\nFROM x\nRUN y\n\n</attached>'
    )
    assert main_replies(env) == [
        "muninn: attached lines 1-2 of '/target/Dockerfile', which has 2 lines\n\nanswer to UNIT-1",
        "answer to UNIT-2",
    ]


def test_a_folder_starts_the_sub_agent_with_its_list_and_tells_the_main_agent(env: Env) -> None:
    (env.store.source_dir("demo") / "pkg" / "sub").mkdir(parents=True)
    (env.store.source_dir("demo") / "pkg" / "a.py").write_text("a = 1\n", encoding="utf-8")
    env.script.main = [
        lambda messages: calls(
            spawn("UNIT-1", agent_id=HUNTER, attachments=[{"path": "/target/pkg"}])
        ),
        lambda messages: valid_output_writes(hunter=False),
    ]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [request] = env.requests("research")
    assert request.messages[1].text == (
        'UNIT-1\n\n<attached path="/target/pkg" folder>\na.py\nsub/\n</attached>'
    )
    assert main_replies(env) == [
        "muninn: '/target/pkg' is a folder, so the list of its entries was attached, "
        "not the text of its files\n\nanswer to UNIT-1"
    ]


def test_a_folder_listing_with_a_name_that_is_not_utf8_starts_no_sub_agent(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    (env.store.source_dir("demo") / "pkg").mkdir()
    list_with_unencodable_name(monkeypatch, env.store.source_dir("demo") / "pkg")
    env.script.main = [
        lambda messages: calls(spawn("UNIT-1", attachments=[{"path": "/target/pkg"}])),
        lambda messages: valid_output_writes(),
    ]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [reply] = main_replies(env)
    assert reply.startswith("error: no sub-agent started")
    assert "'/target/pkg'" in reply
    assert "not UTF-8" in reply
    assert [request.messages[1].text for request in env.requests("research")] == [HUNTER_PROMPT]


def test_an_empty_file_with_start_line_one_starts_the_sub_agent_and_tells_the_main_agent(
    env: Env,
) -> None:
    (env.store.source_dir("demo") / "__init__.py").write_bytes(b"")
    env.script.main = [
        lambda messages: calls(
            spawn(
                "UNIT-1",
                agent_id=HUNTER,
                attachments=[{"path": "/target/__init__.py", "start_line": 1, "end_line": None}],
            )
        ),
        lambda messages: valid_output_writes(hunter=False),
    ]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [request] = env.requests("research")
    assert (
        request.messages[1].text == 'UNIT-1\n\n<attached path="/target/__init__.py">\n\n</attached>'
    )
    assert main_replies(env) == ["muninn: '/target/__init__.py' is empty\n\nanswer to UNIT-1"]


def test_the_reply_is_unchanged_when_an_attachment_needed_no_change(env: Env) -> None:
    env.script.main = [
        lambda messages: calls(
            spawn("UNIT-1", attachments=[{"path": "/target/app.py"}]),
            spawn("UNIT-2", attachments=[{"path": "/target/app.py", "end_line": 1}]),
        ),
        lambda messages: valid_output_writes(),
    ]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert main_replies(env) == ["answer to UNIT-1", "answer to UNIT-2"]


def test_no_more_sub_agent_calls_run_at_once_than_the_limit(env: Env) -> None:
    lock = threading.Lock()
    in_flight = [0]
    peak = [0]
    pair = threading.Barrier(2, timeout=5)

    def slow_answer(messages: Sequence[BaseMessage]) -> AIMessage:
        with lock:
            in_flight[0] += 1
            peak[0] = max(peak[0], in_flight[0])
        pair.wait()
        time.sleep(0.05)
        with lock:
            in_flight[0] -= 1
        return sub_answer(messages)

    env.script.sub = slow_answer
    env.script.main = [lambda messages: calls(*(spawn(f"UNIT-{n}") for n in range(1, 5)))]

    run = env.start(max_subagents=2)

    assert peak[0] == 2
    assert run.status is RunStatus.FAILED
    replies = [output.text for output in tool_outputs(env.requests("main")[1].messages)]
    assert replies == [f"answer to UNIT-{n}" for n in range(1, 5)]


def test_a_budget_reached_inside_a_sub_agent_stops_the_run_and_every_thread(env: Env) -> None:
    def three_calls(messages: Sequence[BaseMessage]) -> AIMessage:
        done = len(tool_outputs(messages))
        return calls(("read_file", {"path": "/target/app.py"})) if done < 2 else text("found")

    env.script.sub = three_calls
    env.script.main = [lambda messages: calls(*(spawn(f"UNIT-{n}") for n in range(1, 5)))]
    before = set(threading.enumerate())

    run = env.start(max_subagents=2, budget=0.50)

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason is not None
    assert run.stop_reason.startswith("budget of $0.50 reached")
    node = env.node(run)
    assert node.status is NodeStatus.FAILED
    assert node.error == run.stop_reason
    assert node.cost_usd is not None
    assert 0.50 <= node.cost_usd < 0.50 + 2 * 0.12
    made = len(env.model.requests)
    time.sleep(0.2)
    assert len(env.model.requests) == made
    assert [thread for thread in threading.enumerate() if thread not in before] == []


def test_a_usage_limit_in_one_sub_agent_stops_the_others_before_their_next_call(
    env: Env,
) -> None:
    lock = threading.Lock()
    arrivals = itertools.count()
    pair = threading.Barrier(2, timeout=5)

    def first_fails(messages: Sequence[BaseMessage]) -> AIMessage:
        with lock:
            arrival = next(arrivals)
        if arrival < 2:
            pair.wait()
            if arrival == 0:
                raise UsageLimitError("usage limit reached")
            time.sleep(0.2)
        if len(tool_outputs(messages)) < 5:
            return calls(("read_file", {"path": "/target/app.py"}))
        return text("found")

    env.script.sub = first_fails
    env.script.main = [lambda messages: calls(*(spawn(f"UNIT-{n}") for n in range(1, 5)))]
    before = set(threading.enumerate())

    run = env.start(max_subagents=2)

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason == "usage limit reached"
    assert len(env.requests("research")) == 1
    assert [thread for thread in threading.enumerate() if thread not in before] == []


def test_a_tool_that_finished_before_another_tool_of_its_turn_raised_is_recorded(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    read_done = threading.Event()
    original = Folders.read_file

    @functools.wraps(original)
    def read_then_signal(
        self: Folders, path: str, start_line: int = 1, end_line: int | None = None
    ) -> str:
        try:
            return original(self, path, start_line, end_line)
        finally:
            read_done.set()

    def limited_after_the_read(messages: Sequence[BaseMessage]) -> AIMessage:
        assert read_done.wait(timeout=5)
        raise UsageLimitError("usage limit reached")

    monkeypatch.setattr(Folders, "read_file", read_then_signal)
    env.script.sub = limited_after_the_read
    env.script.main = [
        lambda messages: calls(("read_file", {"path": "/target/app.py"}), spawn("UNIT-1 check"))
    ]

    run = env.start()

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason == "usage limit reached"
    lines = env.store.read_messages(run.id, "audit")
    assert [line["role"] for line in lines] == ["system", "muninn", "assistant", "tool"]
    assert lines[-1]["tool_call_id"] == lines[-2]["tool_calls"][0]["id"]
    assert env.node(run).tool_calls == 1


def test_an_output_the_check_refuses_fails_the_node_and_stays(env: Env) -> None:
    env.script.main = [
        lambda messages: calls(
            ("write_file", {"path": "/output/REPORT.md", "content": "# Report\n"})
        )
    ]

    run = env.start()

    assert run.status is RunStatus.FAILED
    node = env.node(run)
    assert node.status is NodeStatus.FAILED
    assert node.error is not None
    assert "did not pass muninn's check" in node.error
    assert "run-metadata.json is missing from the output folder" in node.error
    assert env.store.read_node_result(run.id, "audit") is None
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    assert (output / "REPORT.md").read_text(encoding="utf-8") == "# Report\n"


def refused_output() -> AIMessage:
    return calls(("write_file", {"path": "/output/REPORT.md", "content": "# Report\n"}))


def stop(messages: Sequence[BaseMessage]) -> AIMessage:
    return text("stopping")


def first_message(run: Run) -> str:
    return f"{TASK}\n\n{RUN_FACTS.format(repo=run.project, source_ref=run.source_snapshot)}"


def muninn_messages(env: Env, run: Run) -> list[str]:
    return [
        line["content"]
        for line in env.store.read_messages(run.id, "audit")
        if line["role"] == "muninn"
    ]


def test_an_output_accepted_at_once_sends_no_message_back(env: Env) -> None:
    env.script.main = [lambda messages: valid_output_writes()]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert muninn_messages(env, run) == [first_message(run)]
    assert len(env.requests("main")) == 2


def test_a_refused_output_goes_back_to_the_agent_and_a_fix_ends_the_node(env: Env) -> None:
    env.script.main = [
        lambda messages: refused_output(),
        stop,
        lambda messages: valid_output_writes(),
        stop,
    ]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [task, correction] = muninn_messages(env, run)
    assert task == first_message(run)
    assert correction.startswith("muninn checked the output folder after you stopped")
    assert "- run-metadata.json is missing from the output folder; write it there." in correction
    assert "This is correction 1 of 2" in correction
    sent = [m.text for m in env.requests("main")[2].messages if m.type == "human"]
    assert sent == [first_message(run), correction]
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    assert AuditOutput.from_json(saved).files == [
        "REPORT.md",
        "coverage-ledger.json",
        "findings.json",
        "run-metadata.json",
    ]


def test_an_output_that_is_still_refused_after_two_rounds_fails_the_node(env: Env) -> None:
    env.script.main = [lambda messages: refused_output(), stop]

    run = env.start()

    assert run.status is RunStatus.FAILED
    node = env.node(run)
    assert node.error is not None
    assert "did not pass muninn's check" in node.error
    assert "run-metadata.json is missing from the output folder" in node.error
    corrections = muninn_messages(env, run)[1:]
    assert [message.count("This is correction") for message in corrections] == [1, 1]
    assert "correction 1 of 2" in corrections[0]
    assert "correction 2 of 2" in corrections[1]
    assert len(env.requests("main")) == 4
    assert env.store.read_node_result(run.id, "audit") is None
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    assert (output / "REPORT.md").read_text(encoding="utf-8") == "# Report\n"


def test_an_output_fixed_in_the_second_round_ends_the_node_with_two_corrections(
    env: Env,
) -> None:
    env.script.main = [
        lambda messages: refused_output(),
        stop,
        stop,
        lambda m: valid_output_writes(),
    ]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert env.node(run).status is NodeStatus.SUCCEEDED
    [task, first, second] = muninn_messages(env, run)
    assert task == first_message(run)
    assert "correction 1 of 2" in first
    assert "correction 2 of 2" in second
    assert len(env.requests("main")) == 5
    assert env.store.read_node_result(run.id, "audit") is not None


def confirmed_writes() -> AIMessage:
    return output_writes([confirmed_record(), needs_validation_record(), rejected_record()])


def unconfirmed_writes() -> AIMessage:
    records = [
        needs_validation_record("src-handler-missing-check"),
        needs_validation_record(),
        rejected_record(),
    ]
    return output_writes(records)


def test_a_confirmed_record_goes_back_to_the_agent_and_a_fix_ends_the_node(env: Env) -> None:
    env.script.main = [
        lambda messages: confirmed_writes(),
        stop,
        lambda messages: unconfirmed_writes(),
        stop,
    ]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [task, correction] = muninn_messages(env, run)
    assert task == first_message(run)
    assert "src-handler-missing-check" in correction
    assert "needs_validation" in correction
    assert "This is correction 1 of 2" in correction
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    assert AuditOutput.from_json(saved).records["confirmed"] == 0


def test_a_confirmed_record_that_stays_after_two_rounds_fails_the_node(env: Env) -> None:
    env.script.main = [lambda messages: confirmed_writes(), stop]

    run = env.start()

    assert run.status is RunStatus.FAILED
    node = env.node(run)
    assert node.error is not None
    assert "did not pass muninn's check" in node.error
    assert "src-handler-missing-check" in node.error
    assert len(muninn_messages(env, run)) == 3
    assert env.store.read_node_result(run.id, "audit") is None


def test_a_validator_that_did_not_run_fails_the_node_without_a_correction(env: Env) -> None:
    class CannotStart(NodeSkillScripts):
        def validate_coverage_ledger(self, path: Path) -> ScriptRun:
            return ScriptRun(exit_code=NOT_RUN, output="Node.js could not be started: boom")

    env.script.main = [lambda messages: valid_output_writes()]

    run = env.engine(scripts=CannotStart).start(env.project, env.flow())

    assert run.status is RunStatus.FAILED
    assert env.node(run).status is NodeStatus.FAILED
    assert env.node(run).error == "Node.js could not be started: boom"
    assert muninn_messages(env, run) == [first_message(run)]
    assert len(env.requests("main")) == 2
    assert env.store.read_node_result(run.id, "audit") is None
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    assert (output / "run-metadata.json").is_file()


def read_with_reply_id(reply_id: str) -> Turn:
    def turn(messages: Sequence[BaseMessage]) -> AIMessage:
        return calls(("read_file", {"path": "/target/app.py"})).model_copy(update={"id": reply_id})

    return turn


def test_a_budget_counts_every_main_reply_even_when_the_provider_repeats_a_reply_id(
    env: Env,
) -> None:
    env.script.main = [read_with_reply_id("resp_1")] * 3

    run = env.start(budget=0.22)

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason is not None
    assert run.stop_reason.startswith("budget of $0.22 reached")
    assert len(env.requests("main")) == 2
    node = env.node(run)
    assert (node.input_tokens, node.output_tokens) == (200, 20)
    assert node.cost_usd == pytest.approx(priced(env.requests("main"), "scripted"))
    lines = env.store.read_messages(run.id, "audit")
    assert [line["role"] for line in lines].count("assistant") == 2


def test_a_budget_counts_every_sub_agent_reply_even_when_the_provider_repeats_a_reply_id(
    env: Env,
) -> None:
    env.script.main = [lambda messages: calls(spawn("UNIT-1 check the router"))]
    sub_turn = read_with_reply_id("resp_1")
    sub_calls = itertools.count(1)
    env.script.sub = lambda messages: (
        sub_turn(messages) if next(sub_calls) <= 4 else sub_answer(messages)
    )

    run = env.start(max_subagents=1, subagent_model="codex:scripted-sub", budget=2.0)

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason is not None
    assert run.stop_reason.startswith("budget of $2.00 reached")
    sub_requests = env.requests("research")
    assert len(sub_requests) == 2
    [record] = env.store.list_subagents(run.id, "audit")
    assert record.model_calls == 2
    assert record.cost_usd == pytest.approx(priced(sub_requests, "scripted-sub"))


def test_a_budget_reached_in_a_round_stops_the_run(env: Env) -> None:
    env.script.main = [lambda messages: refused_output(), stop]

    run = env.start(budget=0.22)

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason is not None
    assert run.stop_reason.startswith("budget of $0.22 reached")
    assert env.node(run).error == run.stop_reason
    assert len(env.requests("main")) == 2
    assert env.store.read_node_result(run.id, "audit") is None
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    assert (output / "REPORT.md").read_text(encoding="utf-8") == "# Report\n"


class NoNode(NodeSkillScripts):
    def prepare(self) -> None:
        raise ToolUnavailableError("The audit flow needs Node.js, and it is not installed.")


def test_a_start_without_node_ends_before_any_model_call_and_records_no_run(env: Env) -> None:
    with pytest.raises(ToolUnavailableError, match=r"needs Node\.js"):
        env.engine(scripts=NoNode).start(env.project, env.flow())

    assert env.model.requests == []
    assert env.store.list_runs() == []


def test_a_resume_and_a_rerun_without_node_end_before_any_model_call(env: Env) -> None:
    run = env.start()
    assert run.status is RunStatus.FAILED
    made = len(env.model.requests)

    with pytest.raises(ToolUnavailableError, match=r"needs Node\.js"):
        env.engine(scripts=NoNode).resume(run.id)
    with pytest.raises(ToolUnavailableError, match=r"needs Node\.js"):
        env.engine(scripts=NoNode).rerun(run.id, env.flow(), "audit")

    assert len(env.model.requests) == made
    assert [row.id for row in env.store.list_runs()] == [run.id]
    assert env.store.get_run(run.id).status is RunStatus.FAILED


def test_a_rerun_that_keeps_the_audit_node_needs_no_node(env: Env) -> None:
    env.script.main = [lambda messages: valid_output_writes()]
    env.model.answer = lambda messages: {"findings": []}
    flow = env.flow(4, None, REPORT_NODE)
    run = env.engine().start(env.project, flow)
    assert run.status is RunStatus.SUCCEEDED, run.stop_reason

    again = env.engine(scripts=NoNode).rerun(run.id, flow, "report")

    assert again.status is RunStatus.SUCCEEDED, again.stop_reason


def test_a_second_start_of_the_node_begins_with_an_empty_output_folder(env: Env) -> None:
    seen: list[list[str]] = []

    def look_then_write(messages: Sequence[BaseMessage]) -> AIMessage:
        seen.append(sorted(path.name for path in env.running_output().iterdir()))
        return calls(("write_file", {"path": "/output/REPORT.md", "content": "x"}))

    env.script.main = [look_then_write]
    run = env.start()
    assert run.status is RunStatus.FAILED
    env.script.main_calls = 0
    env.script.main = [look_then_write, lambda messages: valid_output_writes()]

    resumed = env.engine().resume(run.id)

    assert resumed.status is RunStatus.SUCCEEDED, resumed.stop_reason
    assert seen == [[], []]
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    assert "REPORT.md" in saved["files"]


def test_a_run_whose_skill_digest_differs_from_the_bundled_skill_is_refused(env: Env) -> None:
    with pytest.raises(FlowLoadError, match="bundled skill is now at"):
        env.engine().start(env.project, env.flow(digest="0" * 64))

    assert env.model.requests == []
    assert env.store.list_runs() == []


def test_a_resume_after_the_bundled_skill_changed_is_refused_before_any_model_call(
    env: Env,
) -> None:
    run = env.start()
    assert run.status is RunStatus.FAILED
    made = len(env.model.requests)
    with (env.skill / "SKILL.md").open("a", encoding="utf-8") as handle:
        handle.write("\nchanged\n")

    with pytest.raises(FlowLoadError, match="skill security-audit"):
        env.engine().resume(run.id)

    assert len(env.model.requests) == made
    assert env.store.get_run(run.id).status is RunStatus.FAILED


def test_the_folder_rules_hold_through_a_run_judged_by_the_disk(env: Env) -> None:
    turn = first_turn(env.outside)

    def first(messages: Sequence[BaseMessage]) -> AIMessage:
        plant_output(env.running_output(), env.outside)
        return calls(*[(case.tool, case.args) for case in turn], spawn("UNIT-1 try writing"))

    def sub_cases(messages: Sequence[BaseMessage]) -> AIMessage:
        if tool_outputs(messages):
            return text("sub done")
        return calls(*[(case.tool, case.args) for case in SUBAGENT_CASES])

    env.script.main = [
        first,
        lambda messages: calls(*[(case.tool, case.args) for case in SECOND_TURN]),
    ]
    env.script.sub = sub_cases
    before, strays = env.watched(), stray_paths()

    run = env.start()

    main_replies = replies_in_order(env.requests("main")[-1], skip="spawn_subagent")
    sub_replies = replies_in_order(env.requests("research")[-1])
    wrong = [
        (case.label, answer)
        for case, answer in [
            *zip([*turn, *SECOND_TURN], main_replies, strict=True),
            *zip(SUBAGENT_CASES, sub_replies, strict=True),
        ]
        if not judged(case, answer)
    ]
    assert wrong == []
    assert env.watched() == before
    assert stray_paths() == strays
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    assert (output / "REPORT.md").read_text(encoding="utf-8") == "# REPORT\n"
    assert (output / ".notes").read_text(encoding="utf-8") == "x"
    assert (output / "sub" / "x.txt").read_text(encoding="utf-8") == "x"
    assert (output / "sub" / "linked.txt").read_text(encoding="utf-8") == "x"
    assert not (output / "sub.txt").exists()


def replies_in_order(request: Request, skip: str | None = None) -> list[str]:
    by_id = {output.tool_call_id: output.text for output in tool_outputs(request.messages)}
    return [
        by_id[str(call["id"])]
        for message in request.messages
        if isinstance(message, AIMessage)
        for call in message.tool_calls
        if call["name"] != skip
    ]


def test_a_rerun_from_a_later_node_keeps_the_audit_result_and_its_output_folder(env: Env) -> None:
    env.script.main = [lambda messages: valid_output_writes()]
    env.model.answer = lambda messages: {"findings": []}
    flow = env.flow(4, None, REPORT_NODE)
    run = env.engine().start(env.project, flow)
    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    main_calls = len(env.requests("main"))

    again = env.engine().rerun(run.id, flow, "report")

    assert again.status is RunStatus.SUCCEEDED, again.stop_reason
    assert len(env.requests("main")) == main_calls
    assert env.store.read_node_result(again.id, "audit") == env.store.read_node_result(
        run.id, "audit"
    )
    assert env.store.read_messages(again.id, "audit") == env.store.read_messages(run.id, "audit")
    before, after = env.store.node_output(run.id, "audit"), env.store.node_output(again.id, "audit")
    assert before is not None
    assert after is not None
    assert before != after
    assert snapshot_relative(after) == snapshot_relative(before)


def test_a_rerun_cannot_keep_an_audit_node_whose_output_folder_is_gone(env: Env) -> None:
    env.script.main = [lambda messages: valid_output_writes()]
    env.model.answer = lambda messages: {"findings": []}
    flow = env.flow(4, None, REPORT_NODE)
    run = env.engine().start(env.project, flow)
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    shutil.rmtree(output)

    with pytest.raises(RunNotResumableError, match="no output folder for audit node 'audit'"):
        env.engine().rerun(run.id, flow, "report")


def snapshot_relative(folder: Path) -> dict[str, str]:
    return {
        str(Path(path).relative_to(folder)): digest for path, digest in snapshot(folder).items()
    }


def test_a_budget_stop_keeps_the_tool_results_of_the_last_main_turn(env: Env) -> None:
    env.script.main = [lambda messages: calls(("read_file", {"path": "/target/app.py"}))]

    run = env.start(budget=0.12)

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason is not None
    assert run.stop_reason.startswith("budget of $0.12 reached")
    lines = env.store.read_messages(run.id, "audit")
    assert [line["role"] for line in lines] == ["system", "muninn", "assistant", "tool"]
    assert lines[-1]["tool_call_id"] == lines[-2]["tool_calls"][0]["id"]


def fail_unit_two(error: Exception) -> Turn:
    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        if messages[1].text.startswith("UNIT-2"):
            raise error
        return sub_answer(messages)

    return answer


def test_a_model_call_error_in_one_sub_agent_is_a_reply_and_the_audit_goes_on(env: Env) -> None:
    long_line = "x" * 600
    env.script.sub = fail_unit_two(ModelCallError(f"API call failed: {long_line}\nsecond line"))
    env.script.main = [three_spawns, lambda messages: valid_output_writes(hunter=False)]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    replies = [output.text for output in tool_outputs(env.requests("main")[1].messages)]
    assert replies == [
        "answer to UNIT-1 check the router",
        f"error: the sub-agent failed: {('API call failed: ' + long_line)[:500]}",
        "answer to UNIT-3 check the parser",
    ]
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    assert AuditOutput.from_json(saved).subagents == 3


def test_a_sub_agent_keeps_its_last_tool_result_when_another_sub_agent_fails(env: Env) -> None:
    pair = threading.Barrier(2, timeout=5)

    def one_fails_after_the_other_reads(messages: Sequence[BaseMessage]) -> AIMessage:
        if tool_outputs(messages):
            return sub_answer(messages)
        pair.wait()
        if messages[1].text.startswith("UNIT-1"):
            raise RuntimeError("bug in muninn")
        time.sleep(0.2)
        return calls(("read_file", {"path": "/target/app.py"}))

    env.script.sub = one_fails_after_the_other_reads
    env.script.main = [lambda messages: calls(spawn("UNIT-1 check"), spawn("UNIT-2 check"))]

    run = env.start()

    assert run.status is RunStatus.FAILED
    talks = conversations(env, run)
    records = {talks[r.number][1]["content"]: r for r in env.store.list_subagents(run.id, "audit")}
    reader = records["UNIT-2 check"]
    assert [line["role"] for line in talks[reader.number]] == [
        "system",
        "main",
        "assistant",
        "tool",
    ]
    assert reader.tool_calls == 1
    assert records["UNIT-1 check"].status is SubagentStatus.FAILED


def test_a_model_call_error_in_the_main_conversation_fails_the_node(env: Env) -> None:
    def refused(messages: Sequence[BaseMessage]) -> AIMessage:
        raise ModelCallError("API call failed: main")

    env.script.main = [refused]

    run = env.start()

    assert run.status is RunStatus.FAILED
    assert env.node(run).error == "API call failed: main"


def test_an_unexpected_error_in_a_sub_agent_still_fails_the_node(env: Env) -> None:
    env.script.sub = fail_unit_two(RuntimeError("bug in muninn"))
    env.script.main = [three_spawns, lambda messages: valid_output_writes()]

    run = env.start()

    assert run.status is RunStatus.FAILED
    assert env.node(run).error == "bug in muninn"


def test_attachments_above_the_cap_start_no_sub_agent(env: Env) -> None:
    source = env.store.source_dir("demo")
    (source / "big.txt").write_text("x" * 150_000, encoding="utf-8")
    env.script.main = [
        lambda messages: calls(
            spawn("UNIT-1", attachments=[{"path": "/target/big.txt"}] * 2),
            spawn("UNIT-2", agent_id=HUNTER),
        ),
        lambda messages: valid_output_writes(hunter=False),
    ]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    replies = [output.text for output in tool_outputs(env.requests("main")[1].messages)]
    assert replies[0].startswith("error: no sub-agent started")
    assert "line range" in replies[0]
    assert replies[1] == "answer to UNIT-2"
    assert len(env.requests("research")) == 1
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    assert AuditOutput.from_json(saved).subagents == 1


MIXED_ATTACHMENT = '\n\n<attached path="/target/mixed.txt">\none\r\ntwo\nthree\r\nfour\n</attached>'


def used(lines: Sequence[dict[str, Any]]) -> tuple[int, int, float]:
    usage = [line["usage"] for line in lines if "usage" in line]
    return (
        sum(entry["input_tokens"] for entry in usage),
        sum(entry["output_tokens"] for entry in usage),
        sum(entry["cost_usd"] for entry in usage),
    )


def priced(requests: Sequence[Request], model: str) -> float:
    rates = PRICES[model].rates
    total = 0.0
    for request in requests:
        usage = request.reply.usage_metadata
        assert usage is not None
        total += usage["input_tokens"] * rates.input + usage["output_tokens"] * rates.output
    return total


def read_once_then_answer(messages: Sequence[BaseMessage]) -> AIMessage:
    if tool_outputs(messages):
        return sub_answer(messages)
    return calls(("read_file", {"path": "/target/app.py"}))


def two_reads_then_answer(messages: Sequence[BaseMessage]) -> AIMessage:
    if len(tool_outputs(messages)) < 2:
        return calls(("read_file", {"path": "/target/app.py"}))
    return text("found")


def conversations(env: Env, run: Run) -> dict[int, list[dict[str, Any]]]:
    return {
        record.number: env.store.read_subagent_messages(run.id, "audit", record.number)
        for record in env.store.list_subagents(run.id, "audit")
    }


def test_each_sub_agent_is_recorded_with_its_own_conversation_and_totals(env: Env) -> None:
    (env.store.source_dir("demo") / "mixed.txt").write_bytes(b"one\r\ntwo\nthree\r\nfour")
    env.script.sub = read_once_then_answer
    env.script.main = [
        lambda messages: calls(
            spawn(
                "UNIT-1 check the router",
                agent_id=HUNTER,
                attachments=[{"path": "/target/mixed.txt"}],
            ),
            spawn("UNIT-2 check the store", role="general"),
            spawn("UNIT-3 check the parser"),
        ),
        lambda messages: valid_output_writes(hunter=False),
    ]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    records = env.store.list_subagents(run.id, "audit")
    talks = conversations(env, run)
    assert [record.number for record in records] == [1, 2, 3]
    prompts = {number: lines[1]["content"] for number, lines in talks.items()}
    assert sorted((prompts[record.number].splitlines()[0], record.role) for record in records) == [
        ("UNIT-1 check the router", "research"),
        ("UNIT-2 check the store", "general"),
        ("UNIT-3 check the parser", "research"),
    ]
    assert "UNIT-1 check the router" + MIXED_ATTACHMENT in prompts.values()
    for record in records:
        lines = talks[record.number]
        assert [line["role"] for line in lines] == [
            "system",
            "main",
            "assistant",
            "tool",
            "assistant",
        ]
        assert lines[0]["content"] == SUBAGENT_INSTRUCTIONS.format(
            role=record.role, work=ROLE_WORK[record.role], skill=SKILL
        )
        assert lines[2]["tool_calls"][0]["name"] == "read_file"
        assert lines[3]["tool_call_id"] == lines[2]["tool_calls"][0]["id"]
        assert lines[4]["content"] == f"answer to {prompts[record.number].splitlines()[0]}"
        assert used(lines) == pytest.approx((200, 15, 200 * 0.001 + 15 * 0.002))
        assert (record.status, record.model, record.billing, record.error) == (
            SubagentStatus.DONE,
            "codex:scripted",
            Billing.SUBSCRIPTION,
            None,
        )
        assert (record.input_tokens, record.output_tokens, record.model_calls) == (200, 15, 2)
        assert (record.tool_calls, record.cached_input_tokens) == (1, 0)
        assert record.cost_usd == pytest.approx(used(lines)[2])
        assert record.finished_at is not None
        assert record.finished_at >= record.started_at
    main_in, main_out, main_cost = used(env.store.read_messages(run.id, "audit"))
    node = env.node(run)
    assert (node.input_tokens, node.output_tokens) == (main_in + 600, main_out + 45)
    assert node.cost_usd == pytest.approx(main_cost + sum(r.cost_usd or 0 for r in records))
    assert node.cost_usd == pytest.approx(priced(env.model.requests, "scripted"))
    assert node.tool_calls == 6 + 3


def test_each_conversation_is_priced_at_the_model_that_ran_it(env: Env) -> None:
    env.script.sub = read_once_then_answer
    env.script.main = [three_spawns, lambda messages: valid_output_writes(hunter=False)]

    run = env.start(subagent_model="codex:scripted-sub")

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    sub_rates = PRICES["scripted-sub"].rates
    records = env.store.list_subagents(run.id, "audit")
    assert len(records) == 3
    for record in records:
        assert record.model == "codex:scripted-sub"
        expected = record.input_tokens * sub_rates.input + record.output_tokens * sub_rates.output
        assert record.cost_usd == pytest.approx(expected)
        for line in env.store.read_subagent_messages(run.id, "audit", record.number):
            if "usage" in line:
                usage = line["usage"]
                assert usage["cost_usd"] == pytest.approx(
                    usage["input_tokens"] * sub_rates.input
                    + usage["output_tokens"] * sub_rates.output
                )
    main_cost = priced(env.requests("main"), "scripted")
    sub_cost = priced(env.requests("research", "general"), "scripted-sub")
    assert used(env.store.read_messages(run.id, "audit"))[2] == pytest.approx(main_cost)
    assert sum(record.cost_usd or 0 for record in records) == pytest.approx(sub_cost)
    assert env.node(run).cost_usd == pytest.approx(main_cost + sub_cost)


def test_a_budget_counts_sub_agent_calls_at_their_own_price(env: Env) -> None:
    env.script.sub = two_reads_then_answer
    env.script.main = [lambda messages: calls(*(spawn(f"UNIT-{n}") for n in range(1, 5)))]
    sub_call = 100 * 0.01 + 10 * 0.02

    run = env.start(max_subagents=2, subagent_model="codex:scripted-sub", budget=3.0)

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason is not None
    assert run.stop_reason.startswith("budget of $3.00 reached")
    node = env.node(run)
    assert node.cost_usd is not None
    assert 3.0 <= node.cost_usd < 3.0 + 2 * sub_call
    assert node.cost_usd == pytest.approx(
        priced(env.requests("main"), "scripted") + priced(env.requests("research"), "scripted-sub")
    )
    made = len(env.model.requests)
    time.sleep(0.2)
    assert len(env.model.requests) == made
    records = env.store.list_subagents(run.id, "audit")
    assert records
    assert [r for r in records if r.status is SubagentStatus.RUNNING] == []
    failed = [r for r in records if r.status is SubagentStatus.FAILED]
    assert failed
    assert all((r.error or "").startswith("budget of $3.00 reached") for r in failed)
    assert all(r.finished_at is not None for r in records)


def test_a_sub_agent_model_without_a_price_is_refused_before_any_model_call(env: Env) -> None:
    with pytest.raises(ModelUnavailableError, match="codex:unpriced"):
        env.engine().start(env.project, env.flow(subagent_model="codex:unpriced"))

    assert env.model.requests == []
    assert env.store.list_runs() == []


def test_a_summarizer_call_inside_a_sub_agent_counts_in_that_sub_agent(env: Env) -> None:
    sub_calls = itertools.count()

    def reads_three_files(messages: Sequence[BaseMessage]) -> AIMessage:
        if next(sub_calls) < 3:
            return calls(("read_file", {"path": "/target/app.py"}))
        return text("found")

    env.script.sub = reads_three_files
    env.script.main = [
        lambda messages: calls(spawn("UNIT-1 read a lot", agent_id=HUNTER)),
        lambda messages: valid_output_writes(hunter=False),
    ]

    run = env.start(summary_trigger_tokens=1)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [record] = env.store.list_subagents(run.id, "audit")
    lines = env.store.read_subagent_messages(run.id, "audit", 1)
    assert any(
        line["role"] == "summary" and "SUMMARY of the audit so far" in line["content"]
        for line in lines
    )
    sub_in, sub_out, _ = used(lines)
    summaries = record.model_calls - sum(line["role"] == "assistant" for line in lines)
    assert summaries >= 1
    assert (record.input_tokens - sub_in, record.output_tokens - sub_out) == (
        100 * summaries,
        5 * summaries,
    )
    main_in, _, _ = used(env.store.read_messages(run.id, "audit"))
    main_summaries = len(env.requests("summary")) - summaries
    assert env.node(run).input_tokens == main_in + record.input_tokens + 100 * main_summaries


def test_a_sub_agent_whose_model_call_failed_is_recorded_as_failed(env: Env) -> None:
    env.script.sub = fail_unit_two(ModelCallError("API call failed: overloaded\nsecond line"))
    env.script.main = [three_spawns, lambda messages: valid_output_writes(hunter=False)]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    talks = conversations(env, run)
    outcome = sorted(
        (talks[r.number][1]["content"], r.status, r.error)
        for r in env.store.list_subagents(run.id, "audit")
    )
    assert outcome == [
        ("UNIT-1 check the router", SubagentStatus.DONE, None),
        (
            "UNIT-2 check the store",
            SubagentStatus.FAILED,
            "API call failed: overloaded\nsecond line",
        ),
        ("UNIT-3 check the parser", SubagentStatus.DONE, None),
    ]


def test_a_resumed_audit_node_starts_again_without_the_earlier_sub_agents(env: Env) -> None:
    env.script.sub = two_reads_then_answer
    env.script.main = [
        lambda messages: calls(
            ("write_file", {"path": "/output/REPORT.md", "content": "first"}),
            *(spawn(f"FIRST-{n}") for n in range(1, 5)),
        )
    ]
    run = env.start(max_subagents=2, budget=0.50)
    assert run.status is RunStatus.STOPPED
    assert env.store.list_subagents(run.id, "audit")
    seen: list[tuple[list[str], int]] = []

    def look_then_spawn(messages: Sequence[BaseMessage]) -> AIMessage:
        names = sorted(path.name for path in env.running_output().iterdir())
        seen.append((names, len(env.store.list_subagents(run.id, "audit"))))
        return calls(spawn("SECOND-1", agent_id=HUNTER), spawn("SECOND-2", role="general"))

    env.script.main_calls = 0
    env.script.main = [look_then_spawn, lambda messages: valid_output_writes(hunter=False)]

    resumed = env.engine().resume(run.id)

    assert resumed.status is RunStatus.SUCCEEDED, resumed.stop_reason
    assert seen == [([], 0)]
    records = env.store.list_subagents(run.id, "audit")
    assert [(r.number, r.status) for r in records] == [
        (1, SubagentStatus.DONE),
        (2, SubagentStatus.DONE),
    ]
    talks = conversations(env, run)
    assert sorted(lines[1]["content"] for lines in talks.values()) == ["SECOND-1", "SECOND-2"]
    assert "FIRST" not in json.dumps(talks)


def test_a_rerun_that_keeps_an_audit_node_copies_its_sub_agent_records(env: Env) -> None:
    env.script.sub = read_once_then_answer
    env.script.main = [three_spawns, lambda messages: valid_output_writes(hunter=False)]
    env.model.answer = lambda messages: {"findings": []}
    flow = env.flow(4, None, REPORT_NODE)
    run = env.engine().start(env.project, flow)
    assert run.status is RunStatus.SUCCEEDED, run.stop_reason

    again = env.engine().rerun(run.id, flow, "report")

    assert again.status is RunStatus.SUCCEEDED, again.stop_reason
    records = env.store.list_subagents(again.id, "audit")
    assert len(records) == 3
    assert records == env.store.list_subagents(run.id, "audit")
    assert conversations(env, again) == conversations(env, run)


def test_progress_of_sub_agents_arrives_one_event_at_a_time_with_the_node_totals(
    env: Env,
) -> None:
    busy = threading.Lock()
    overlapping: list[RunEvent] = []
    progress: list[NodeProgress] = []

    def observe(event: RunEvent) -> None:
        if not busy.acquire(blocking=False):
            overlapping.append(event)
            return
        try:
            time.sleep(0.01)
            if isinstance(event, NodeProgress):
                progress.append(event)
        finally:
            busy.release()

    env.script.sub = read_once_then_answer
    env.script.main = [three_spawns, lambda messages: valid_output_writes(hunter=False)]

    run = env.start(observer=observe)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert overlapping == []
    assert [event.tool for event in progress].count("read_file") == 3
    replies = [event.input_tokens for event in progress if event.tool is None]
    assert len(replies) == len(env.model.requests)
    assert all(earlier < later for earlier, later in itertools.pairwise(replies))
    assert replies[-1] == env.node(run).input_tokens
    calls_seen = [event.tool_calls for event in progress]
    assert calls_seen == sorted(calls_seen)
    assert calls_seen[-1] == env.node(run).tool_calls


def reading(used_ratio: float) -> Callable[[], Usage | None]:
    window = UsageWindow(minutes=300, used_ratio=used_ratio, resets_at=datetime.now(UTC))
    return lambda: (window,)


def test_a_sub_agents_progress_shows_the_subscription_usage_of_its_own_model(env: Env) -> None:
    progress: list[NodeProgress] = []

    def observe(event: RunEvent) -> None:
        if isinstance(event, NodeProgress):
            progress.append(event)

    sub_chat = chat_for(env.model, usage=reading(0.9))
    provider = provider_for(env.model, usage=reading(0.1), named={"codex:scripted-sub": sub_chat})
    env.script.sub = read_once_then_answer
    env.script.main = [
        lambda messages: calls(spawn("UNIT-1 check", agent_id=HUNTER)),
        lambda messages: valid_output_writes(hunter=False),
    ]

    run = env.start(subagent_model="codex:scripted-sub", observer=observe, provider=provider)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    ratios = [event.usage[0].used_ratio if event.usage else None for event in progress]
    assert ratios.count(0.9) == 3
    assert ratios.count(0.1) == len(progress) - 3
    assert ratios[ratios.index(0.9) :][:3] == [0.9] * 3


def test_each_sub_agent_record_has_the_billing_kind_of_the_model_that_ran_it(env: Env) -> None:
    provider = provider_for(
        env.model, named={"codex:scripted-sub": chat_for(env.model, Billing.API)}
    )
    env.script.main = [three_spawns, lambda messages: valid_output_writes(hunter=False)]

    run = env.start(subagent_model="codex:scripted-sub", provider=provider)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert env.node(run).billing is Billing.SUBSCRIPTION
    records = env.store.list_subagents(run.id, "audit")
    assert [record.billing for record in records] == [Billing.API] * 3


INCOMPLETE = json.dumps(
    {"run_status": "incomplete", "incomplete_reason": "coverage_critic_not_clean"}
)


def critic_reply(missing: int = 0, reassign: int = 0) -> str:
    units = [
        {
            "surface": f"GET /route-{n}",
            "boundary": "http",
            "subsystem": "router",
            "attack_class": "authorization",
            "starting_paths": ["app.py"],
            "selected_companion_blocks": [],
            "excluded_blocks": [],
            "reason": "source-backed coverage gap",
        }
        for n in range(missing)
    ]
    return json.dumps(
        {
            "missing_units": units,
            "reassign_ids": [f"unit-{n}" for n in range(reassign)],
            "resolved_prior_leads": [],
            "stop": missing == 0 and reassign == 0,
        },
        indent=2,
    )


def critic_requests(env: Env) -> list[Request]:
    return [r for r in env.requests("research") if is_critic(r.messages)]


def complete_writes(messages: Sequence[BaseMessage]) -> AIMessage:
    return output_writes(valid_records(), architecture=True)


def incomplete_writes(messages: Sequence[BaseMessage]) -> AIMessage:
    return output_writes(valid_records(), INCOMPLETE, architecture=True)


OWN_REASON = "no_sandbox_to_run_the_target"


def incomplete_metadata() -> str:
    return json.dumps({"run_status": "incomplete", "incomplete_reason": OWN_REASON})


def own_incomplete_writes(messages: Sequence[BaseMessage]) -> AIMessage:
    return output_writes(valid_records(), incomplete_metadata(), architecture=True)


def audit_result(env: Env, run: Run) -> AuditOutput:
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    return AuditOutput.from_json(saved)


def test_a_critic_reply_with_a_missing_unit_goes_back_to_the_agent_and_the_critic_runs_again(
    env: Env,
) -> None:
    reply = critic_reply(missing=1)
    env.script.main = [complete_writes, stop, complete_writes, stop]
    env.script.critic = [reply, critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [task, correction] = muninn_messages(env, run)
    assert task == first_message(run)
    assert reply in correction
    assert "coverage round 1 of 2" in correction
    assert "coverage_id" in correction
    assert [m.text for m in env.requests("main")[2].messages if m.type == "human"] == [
        task,
        correction,
    ]
    assert len(critic_requests(env)) == 2
    result = audit_result(env, run)
    assert result.run_status == "complete"
    assert result.coverage_critic is not None
    assert result.coverage_critic.model_dump() == {
        "corrections": 1,
        "missing_units": 0,
        "reassign_ids": 0,
    }


def test_a_clean_critic_reply_ends_the_node_as_complete_with_no_message_to_the_agent(
    env: Env,
) -> None:
    env.script.main = [complete_writes]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert muninn_messages(env, run) == [first_message(run)]
    assert len(env.requests("main")) == 2
    assert len(critic_requests(env)) == 1
    result = audit_result(env, run)
    assert (result.run_status, result.subagents) == ("complete", 2)
    assert result.coverage_critic is not None
    assert result.coverage_critic.corrections == 0
    [_, record] = env.store.list_subagents(run.id, "audit")
    assert (record.role, record.status) == ("research", SubagentStatus.DONE)


def test_after_the_last_round_an_end_as_incomplete_with_a_reason_succeeds(env: Env) -> None:
    env.script.main = [complete_writes, stop, complete_writes, stop, incomplete_writes, stop]
    env.script.critic = [critic_reply(missing=1), critic_reply(missing=2, reassign=1)]

    run = env.start(critic_rounds=1)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, correction, last] = muninn_messages(env, run)
    assert "coverage round 1 of 1" in correction
    assert "coverage_critic_not_clean" in last
    assert len(critic_requests(env)) == 2
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == (
        "incomplete",
        "coverage_critic_not_clean",
    )
    assert result.coverage_critic is not None
    assert result.coverage_critic.model_dump() == {
        "corrections": 1,
        "missing_units": 2,
        "reassign_ids": 1,
    }


def test_after_the_last_round_an_end_as_complete_fails_the_node_with_the_counts(
    env: Env,
) -> None:
    env.script.main = [complete_writes, stop, complete_writes, stop, stop]
    env.script.critic = [critic_reply(missing=1), critic_reply(missing=2, reassign=1)]

    run = env.start(critic_rounds=1)

    assert run.status is RunStatus.FAILED
    node = env.node(run)
    assert node.status is NodeStatus.FAILED
    assert node.error is not None
    assert "2 missing units" in node.error
    assert "1 unit to reassign" in node.error
    assert "did not end as incomplete" in node.error
    assert len(env.requests("main")) == 5
    assert len(critic_requests(env)) == 2
    assert env.store.read_node_result(run.id, "audit") is None
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    assert (output / "architecture.md").read_text(encoding="utf-8") == ARCHITECTURE


def test_an_unreadable_critic_reply_is_followed_by_a_fresh_critic(env: Env) -> None:
    env.script.main = [complete_writes]
    env.script.critic = ["I could not decide.", critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(critic_requests(env)) == 2
    assert muninn_messages(env, run) == [first_message(run)]
    assert audit_result(env, run).subagents == 3


def test_an_error_reply_from_the_critic_counts_as_unreadable_and_the_critic_runs_again(
    env: Env,
) -> None:
    env.script.main = [complete_writes]
    env.script.critic = [ModelCallError("API call failed"), critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert env.script.critic_calls == 2
    statuses = [r.status for r in env.store.list_subagents(run.id, "audit")]
    assert statuses == [SubagentStatus.DONE, SubagentStatus.FAILED, SubagentStatus.DONE]


@pytest.mark.parametrize(
    "reply",
    [
        "no json at all",
        '{"reassign_ids": []}',
        '{"missing_units": "none"}',
        "[]",
        '{"missing_units": []}',
    ],
)
def test_two_unreadable_critic_replies_fail_the_node(env: Env, reply: str) -> None:
    env.script.main = [complete_writes]
    env.script.critic = [reply, reply]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.FAILED
    node = env.node(run)
    assert node.error is not None
    assert "the final coverage critic gave no readable reply twice" in node.error
    assert len(critic_requests(env)) == 2
    assert env.store.read_node_result(run.id, "audit") is None
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    assert (output / "run-metadata.json").is_file()


def test_a_critic_reply_in_a_code_fence_after_a_sentence_is_read(env: Env) -> None:
    reply = critic_reply(missing=1)
    env.script.main = [complete_writes, stop, complete_writes, stop]
    env.script.critic = [f"Here is my review.\n\n```json\n{reply}\n```\n", critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, correction] = muninn_messages(env, run)
    assert reply in correction
    assert "```" not in correction
    coverage = audit_result(env, run).coverage_critic
    assert coverage is not None
    assert coverage.corrections == 1


def test_with_zero_rounds_no_critic_starts(env: Env) -> None:
    env.script.main = [lambda messages: valid_output_writes()]

    run = env.start(critic_rounds=0)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(env.requests("research", "general")) == 1
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    assert "coverage_critic" not in saved
    assert "open_work" not in saved
    assert AuditOutput.from_json(saved).subagents == 1
    assert muninn_messages(env, run) == [first_message(run)]


def test_an_audit_that_the_agent_ends_as_incomplete_meets_the_critic(env: Env) -> None:
    env.script.main = [own_incomplete_writes]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(critic_requests(env)) == 1
    assert muninn_messages(env, run) == [first_message(run)]
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", OWN_REASON)
    assert result.coverage_critic is not None
    assert result.coverage_critic.corrections == 0


def test_an_incomplete_audit_whose_critic_names_a_missing_unit_gets_the_correction(
    env: Env,
) -> None:
    reply = critic_reply(missing=1)
    env.script.main = [own_incomplete_writes, stop, own_incomplete_writes, stop]
    env.script.critic = [reply, critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [task, correction] = muninn_messages(env, run)
    assert task == first_message(run)
    assert reply in correction
    assert "coverage round 1 of 2" in correction
    assert len(env.requests("main")) == 4
    assert len(critic_requests(env)) == 2
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", OWN_REASON)
    assert result.coverage_critic is not None
    assert result.coverage_critic.model_dump() == {
        "corrections": 1,
        "missing_units": 0,
        "reassign_ids": 0,
    }


def test_an_incomplete_audit_is_accepted_as_it_is_after_the_last_round_with_no_further_message(
    env: Env,
) -> None:
    env.script.main = [own_incomplete_writes, stop, own_incomplete_writes, stop]
    env.script.critic = [critic_reply(missing=1), critic_reply(missing=2, reassign=1)]

    run = env.start(critic_rounds=1)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [task, correction] = muninn_messages(env, run)
    assert task == first_message(run)
    assert "coverage round 1 of 1" in correction
    assert not any(INCOMPLETE_REASON in message for message in muninn_messages(env, run))
    assert len(env.requests("main")) == 4
    assert len(critic_requests(env)) == 2
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", OWN_REASON)
    assert result.coverage_critic is not None
    assert result.coverage_critic.model_dump() == {
        "corrections": 1,
        "missing_units": 2,
        "reassign_ids": 1,
    }


def test_the_critic_is_asked_again_when_a_correction_turns_a_complete_audit_into_an_incomplete_one(
    env: Env,
) -> None:
    env.script.main = [complete_writes, stop, own_incomplete_writes, stop]
    env.script.critic = [critic_reply(missing=1), critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(critic_requests(env)) == 2
    assert len(muninn_messages(env, run)) == 2
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", OWN_REASON)
    assert result.coverage_critic is not None
    assert result.coverage_critic.corrections == 1


def test_an_incomplete_audit_without_a_ledger_and_findings_gets_the_open_work_and_no_critic(
    env: Env,
) -> None:
    metadata = incomplete_metadata()
    env.script.main = [
        lambda messages: calls(
            ("write_file", {"path": "/output/run-metadata.json", "content": metadata}),
            ("write_file", {"path": "/output/REPORT.md", "content": REPORT_TEXT}),
        )
    ]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert critic_requests(env) == []
    [task, first, second] = muninn_messages(env, run)
    assert task == first_message(run)
    assert "- /output/architecture.md is missing." in first
    assert "- /output/coverage-ledger.json holds no coverage unit." in first
    assert "Seed /output/coverage-ledger.json with the coverage units" in first
    assert "This is work round 1." in first
    assert "This is work round 2." in second
    assert len(env.requests("main")) == 4
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", OWN_REASON)
    assert result.coverage_critic is None
    assert result.open_work is not None
    assert result.open_work.model_dump() == {
        "rounds": 2,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": ["architecture.md", "coverage units"],
        "stale_report": False,
    }


def test_an_incomplete_audit_with_an_architecture_file_and_no_ledger_gets_the_missing_units(
    env: Env,
) -> None:
    metadata = incomplete_metadata()
    env.script.main = [
        lambda messages: calls(
            ("write_file", {"path": "/output/run-metadata.json", "content": metadata}),
            ("write_file", {"path": "/output/architecture.md", "content": ARCHITECTURE}),
            ("write_file", {"path": "/output/REPORT.md", "content": REPORT_TEXT}),
        )
    ]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert critic_requests(env) == []
    [task, first, second] = muninn_messages(env, run)
    assert task == first_message(run)
    assert "- /output/coverage-ledger.json holds no coverage unit." in first
    assert "architecture.md is missing" not in first
    assert "Do the skill's reconnaissance" not in first
    assert "This is work round 2." in second
    result = audit_result(env, run)
    assert (result.run_status, result.coverage_critic) == ("incomplete", None)
    assert result.open_work is not None
    assert result.open_work.model_dump() == {
        "rounds": 2,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": ["coverage units"],
        "stale_report": False,
    }


def test_the_model_calls_of_the_critic_count_toward_the_budget(env: Env) -> None:
    env.script.main = [complete_writes, stop, complete_writes]
    env.script.critic = [critic_reply(missing=1)]

    run = env.start(critic_rounds=2, subagent_model="codex:scripted-sub", budget=2.0)

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason is not None
    assert run.stop_reason.startswith("budget of $2.00 reached")
    assert env.node(run).status is NodeStatus.FAILED
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", "budget_reached")
    assert result.stopped_by is not None
    assert result.stopped_by.startswith("budget of $2.00 reached")
    assert len(env.requests("main")) == 2
    assert len(critic_requests(env)) == 1
    [hunter, record] = env.store.list_subagents(run.id, "audit")
    assert record.cost_usd == pytest.approx(priced(critic_requests(env), "scripted-sub"))
    assert env.node(run).cost_usd == pytest.approx(
        priced(env.requests("main"), "scripted") + priced(env.requests("research"), "scripted-sub")
    )
    assert hunter.cost_usd is not None


def test_the_critic_prompt_carries_the_skill_section_the_architecture_and_the_ledger(
    env: Env,
) -> None:
    env.script.main = [complete_writes]
    env.script.critic = [critic_reply()]

    env.start(critic_rounds=2)

    [request] = critic_requests(env)
    prompt = request.messages[1].text
    lines = (env.skill / "HUNTING.md").read_text(encoding="utf-8").splitlines(keepends=True)
    first = next(n for n, line in enumerate(lines) if line.startswith("## Coverage-critic waves"))
    after = next((n for n in range(first + 1, len(lines)) if lines[n].startswith("## ")), None)
    last = len(lines) if after is None else after
    section = "".join(lines[first:last])
    output = env.running_output()
    ledger = (output / "coverage-ledger.json").read_text(encoding="utf-8")
    attachments = (
        f'\n\n<attached path="{SKILL}/HUNTING.md" lines="{first + 1}-{last}">'
        f"\n{section}\n</attached>"
        f'\n\n<attached path="/output/architecture.md">\n{ARCHITECTURE}\n</attached>'
        f'\n\n<attached path="/output/coverage-ledger.json">\n{ledger}\n</attached>'
    )
    assert prompt.endswith(attachments)
    assert prompt.startswith("You are the final-clean coverage critic")
    assert "nothing else" in prompt.removesuffix(attachments)
    assert section.startswith("## Coverage-critic waves\n")
    assert "Require exactly this JSON" in section


def test_the_critic_is_a_research_sub_agent_with_the_read_tools_only(env: Env) -> None:
    env.script.main = [complete_writes]
    env.script.critic = [critic_reply()]

    env.start(critic_rounds=2)

    [request] = critic_requests(env)
    assert request.tools == READ_TOOLS
    system = [m for m in request.messages if isinstance(m, SystemMessage)]
    assert [m.text for m in system] == [
        SUBAGENT_INSTRUCTIONS.format(role="research", work=ROLE_WORK["research"], skill=SKILL)
    ]


def main_instructions(env: Env) -> str:
    return env.requests("main")[0].messages[0].text


def test_the_main_instructions_tell_the_agent_what_muninn_reads_after_it_stops(env: Env) -> None:
    env.script.main = [complete_writes]
    env.script.critic = [critic_reply()]

    env.start(critic_rounds=2)

    text = main_instructions(env)
    assert text.startswith(MAIN_INSTRUCTIONS.format(skill=SKILL, limit=4))
    assert text.endswith(
        "\n\nAfter you stop, muninn reads /output, whatever run_status you wrote. It sends back "
        "the work the output still shows as open: a missing architecture.md, a coverage ledger "
        "with no unit, a unit that is planned or in_progress, a fingerprint that a unit lists "
        "with no record in findings.json, and a REPORT.md that is missing or was written before "
        "the records last changed. When nothing is open, it runs the skill's final "
        "coverage critic itself and sends you its reply when it names missing work. A final "
        "critic that has not run yet is therefore no reason to end as incomplete."
    )


def test_the_main_instructions_say_nothing_about_a_critic_when_none_runs(env: Env) -> None:
    env.script.main = [lambda messages: valid_output_writes()]

    env.start(critic_rounds=0)

    text = main_instructions(env)
    assert "critic" not in text
    assert text.endswith("No other code runs.")


def test_a_critic_reply_with_an_empty_missing_list_and_no_reassign_list_is_not_a_clean_verdict(
    env: Env,
) -> None:
    env.script.main = [complete_writes]
    env.script.critic = ['{"missing_units": []}', critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(critic_requests(env)) == 2
    assert muninn_messages(env, run) == [first_message(run)]
    assert audit_result(env, run).subagents == 3


def test_a_critic_reply_with_missing_units_and_no_reassign_list_goes_back_to_the_agent(
    env: Env,
) -> None:
    units = json.loads(critic_reply(missing=1))["missing_units"]
    reply = json.dumps({"missing_units": units})
    env.script.main = [complete_writes, stop, complete_writes, stop]
    env.script.critic = [reply, critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, correction] = muninn_messages(env, run)
    assert reply in correction
    assert len(critic_requests(env)) == 2


def test_an_error_text_that_holds_a_clean_verdict_is_not_taken_as_the_critic_verdict(
    env: Env,
) -> None:
    clean = '{"missing_units": [], "reassign_ids": []}'
    env.script.main = [complete_writes, stop, complete_writes, stop]
    env.script.critic = [
        ModelCallError(f"API call failed, the body was {clean}"),
        critic_reply(missing=1),
        critic_reply(),
    ]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, correction] = muninn_messages(env, run)
    assert "coverage round 1 of 2" in correction
    assert env.script.critic_calls == 3
    result = audit_result(env, run)
    assert result.coverage_critic is not None
    assert result.coverage_critic.corrections == 1


def large_ledger() -> str:
    scripts = NodeSkillScripts(skill_path("security-audit"))
    units = json.loads(valid_ledger(scripts, FINGERPRINTS))
    units[0]["starting_paths"] = [f"src/dir{n}/file{n}_{'y' * 300}.ts" for n in range(700)]
    ledger = scripts.sorted_ledger(json.dumps(units))
    assert len(ledger) > MAX_ATTACHED_CHARACTERS
    return ledger


def critic_prompt_parts(env: Env) -> tuple[str, list[str]]:
    [request] = critic_requests(env)
    head, *attached = request.messages[1].text.split("\n\n<attached path=")
    return head, [part.split(" ", 1)[0].split(">", 1)[0] for part in attached]


def test_a_ledger_too_large_to_attach_is_left_for_the_critic_to_read(env: Env) -> None:
    env.script.main = [
        lambda messages: output_writes(valid_records(), architecture=True, ledger=large_ledger())
    ]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    head, attached = critic_prompt_parts(env)
    assert attached == [f'"{SKILL}/HUNTING.md"', '"/output/architecture.md"']
    assert "/output/coverage-ledger.json" in head
    assert "read_file" in head


def test_an_architecture_file_too_large_to_attach_is_left_for_the_critic_to_read(env: Env) -> None:
    env.script.main = [
        lambda messages: output_writes(
            valid_records(), architecture=True, architecture_text="a" * (MAX_ATTACHED_CHARACTERS)
        )
    ]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    head, attached = critic_prompt_parts(env)
    assert attached == [f'"{SKILL}/HUNTING.md"', '"/output/coverage-ledger.json"']
    assert "/output/architecture.md" in head
    assert "read_file" in head


def architecture_write(messages: Sequence[BaseMessage]) -> AIMessage:
    return calls(("write_file", {"path": "/output/architecture.md", "content": ARCHITECTURE}))


def test_a_complete_audit_without_architecture_gets_it_as_open_work_before_the_critic_runs(
    env: Env,
) -> None:
    env.script.main = [
        lambda messages: output_writes(valid_records(), report=True),
        stop,
        architecture_write,
        stop,
    ]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=1)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, work] = muninn_messages(env, run)
    assert "- /output/architecture.md is missing." in work
    assert "- Do the skill's reconnaissance and write /output/architecture.md." in work
    assert "muninn checked the output folder" not in work
    assert "Units with no result" not in work
    assert "This is work round 1." in work
    assert len(critic_requests(env)) == 1
    result = audit_result(env, run)
    assert result.run_status == "complete"
    assert result.open_work is not None
    assert result.open_work.model_dump() == {
        "rounds": 1,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": [],
        "stale_report": False,
    }


def test_an_incomplete_audit_without_architecture_gets_it_as_open_work_when_the_critic_is_on(
    env: Env,
) -> None:
    env.script.main = [lambda messages: output_writes(valid_records(), INCOMPLETE, report=True)]

    run = env.start(critic_rounds=1)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, first, second] = muninn_messages(env, run)
    assert "- /output/architecture.md is missing." in first
    assert "work round 2" in second
    assert critic_requests(env) == []
    result = audit_result(env, run)
    assert result.run_status == "incomplete"
    assert result.coverage_critic is None
    assert result.open_work is not None
    assert result.open_work.rounds == 2
    assert result.open_work.missing == ["architecture.md"]


def test_with_zero_rounds_a_complete_audit_needs_no_architecture_file(env: Env) -> None:
    env.script.main = [lambda messages: output_writes(valid_records())]

    run = env.start(critic_rounds=0)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert muninn_messages(env, run) == [first_message(run)]
    assert "architecture.md" not in audit_result(env, run).files


def test_the_correction_sends_a_unit_outside_the_scope_to_the_ledger_as_out_of_scope(
    env: Env,
) -> None:
    env.script.main = [complete_writes, stop, complete_writes, stop]
    env.script.critic = [critic_reply(missing=1), critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, correction] = muninn_messages(env, run)
    assert "out_of_scope" in correction
    assert "outside the review scope" in correction
    assert "no hunter" in correction


SCRIPTS = NodeSkillScripts(skill_path("security-audit"))


def hunt(agent_id: str | None = HUNTER, prompt: str = "HUNT check the router") -> tuple[str, Any]:
    return spawn(prompt, **({} if agent_id is None else {"agent_id": agent_id}))


def unhunted_writes(*, architecture: bool = False) -> AIMessage:
    return output_writes(valid_records(), architecture=architecture, hunter=False)


def unit_ids() -> list[str]:
    return [SCRIPTS.coverage_id(refs) for refs in ALL_REFS]


def test_a_ledger_unit_that_names_an_agent_nobody_started_goes_back_with_the_unit_and_the_id(
    env: Env,
) -> None:
    env.script.main = [
        lambda messages: unhunted_writes(),
        stop,
        lambda messages: calls(hunt()),
        stop,
    ]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [task, correction] = muninn_messages(env, run)
    assert task == first_message(run)
    assert correction.startswith("muninn checked the output folder after you stopped")
    for coverage_id in unit_ids():
        assert f"Coverage ledger unit {coverage_id} names agent_id {HUNTER}" in correction
    assert "no sub-agent was started with that agent_id" in correction
    assert "spawn_subagent" in correction
    assert "This is correction 1 of 2" in correction
    [record] = env.store.list_subagents(run.id, "audit")
    assert record.agent_id == HUNTER


def test_a_ledger_that_still_names_an_agent_nobody_started_after_two_rounds_fails_the_node(
    env: Env,
) -> None:
    env.script.main = [lambda messages: unhunted_writes(), stop]

    run = env.start()

    assert run.status is RunStatus.FAILED
    node = env.node(run)
    assert node.error is not None
    assert "did not pass muninn's check" in node.error
    assert f"names agent_id {HUNTER}" in node.error
    assert env.store.read_node_result(run.id, "audit") is None


def test_a_unit_whose_agent_was_started_passes_with_no_correction(env: Env) -> None:
    env.script.main = [lambda messages: calls(hunt()), lambda messages: unhunted_writes()]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert muninn_messages(env, run) == [first_message(run)]
    [record] = env.store.list_subagents(run.id, "audit")
    assert (record.agent_id, record.status) == (HUNTER, SubagentStatus.DONE)


def test_a_sub_agent_started_without_an_agent_id_has_none_and_the_call_is_as_before(
    env: Env,
) -> None:
    env.script.main = [lambda messages: calls(hunt(None)), stop]

    env.start()

    assert main_replies(env) == ["answer to HUNT check the router"]
    [record] = env.store.list_subagents(env.store.list_runs()[-1].id, "audit")
    assert record.agent_id is None


def test_a_sub_agent_that_started_and_failed_still_counts_as_started(env: Env) -> None:
    env.script.sub = fail_unit_two(ModelCallError("API call failed: overloaded"))
    env.script.main = [
        lambda messages: calls(hunt(HUNTER, "UNIT-2 hunt")),
        lambda messages: unhunted_writes(),
    ]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert muninn_messages(env, run) == [first_message(run)]
    [record] = env.store.list_subagents(run.id, "audit")
    assert (record.agent_id, record.status) == (HUNTER, SubagentStatus.FAILED)


def test_a_sub_agent_that_was_refused_adds_no_agent_id(env: Env) -> None:
    refused = spawn("UNIT-1", attachments=[{"path": "/target/nope.py"}], agent_id=HUNTER)
    env.script.main = [
        lambda messages: calls(refused),
        lambda messages: unhunted_writes(),
        stop,
        lambda messages: calls(hunt()),
        stop,
    ]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, correction] = muninn_messages(env, run)
    assert f"names agent_id {HUNTER}" in correction
    [record] = env.store.list_subagents(run.id, "audit")
    assert record.agent_id == HUNTER


def test_a_second_call_with_the_same_agent_id_starts_no_sub_agent(env: Env) -> None:
    env.script.main = [
        lambda messages: calls(hunt()),
        lambda messages: calls(hunt(HUNTER, "HUNT again")),
        lambda messages: unhunted_writes(),
    ]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [reply] = [output.text for output in tool_outputs(env.requests("main")[2].messages)][1:]
    assert reply.startswith("error: no sub-agent started: ")
    assert HUNTER in reply
    assert len(env.requests("research", "general")) == 1
    assert [r.agent_id for r in env.store.list_subagents(run.id, "audit")] == [HUNTER]


def test_two_calls_of_one_reply_with_the_same_agent_id_start_one_sub_agent(env: Env) -> None:
    env.script.main = [lambda messages: calls(hunt(), hunt(HUNTER, "HUNT twice")), stop]

    env.start()

    refused = [reply.startswith("error: no sub-agent started: ") for reply in main_replies(env)]
    assert sorted(refused) == [False, True]
    assert len(env.requests("research", "general")) == 1


@pytest.mark.parametrize(
    "agent_id", ["Hunter-1", "hunter 1", "hunter/1", "../x", "", "con", "nul", "x" * 65]
)
def test_an_agent_id_the_skill_would_refuse_starts_no_sub_agent(env: Env, agent_id: str) -> None:
    env.script.main = [lambda messages: calls(hunt(agent_id)), stop]

    env.start()

    [reply] = main_replies(env)
    assert reply.startswith("error: no sub-agent started: ")
    assert "agent_id" in reply
    assert env.requests("research", "general") == []
    assert env.store.list_subagents(env.store.list_runs()[-1].id, "audit") == []


def reassigned_writes() -> AIMessage:
    ledger = reassigned_ledger(SCRIPTS, FINGERPRINTS, "old-1")
    return output_writes(valid_records(), ledger=ledger, hunter=False)


def test_an_agent_of_an_archived_attempt_that_nobody_started_goes_back_the_same_way(
    env: Env,
) -> None:
    env.script.main = [
        lambda messages: calls(hunt(HUNTER), hunt("hunter-2", "HUNT again")),
        lambda messages: reassigned_writes(),
        stop,
        lambda messages: calls(hunt("old-1", "HUNT the first attempt")),
        stop,
    ]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, correction] = muninn_messages(env, run)
    assert f"Coverage ledger unit {unit_ids()[0]} names agent_id old-1" in correction
    assert HUNTER not in correction
    assert "hunter-2" not in correction


def test_the_final_critic_has_no_agent_id_and_a_ledger_naming_an_unstarted_id_is_still_refused(
    env: Env,
) -> None:
    ghosts = valid_ledger(SCRIPTS, FINGERPRINTS).replace(HUNTER, "ghost-9")
    env.script.main = [
        complete_writes,
        stop,
        lambda messages: output_writes(
            valid_records(), architecture=True, ledger=ghosts, hunter=False
        ),
        stop,
        lambda messages: output_writes(valid_records(), architecture=True, hunter=False),
        stop,
    ]
    env.script.critic = [critic_reply(missing=1), critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, coverage_round, ghost_round] = muninn_messages(env, run)
    assert "coverage round 1 of 2" in coverage_round
    assert "names agent_id ghost-9" in ghost_round
    assert len(critic_requests(env)) == 2
    assert [(r.number, r.agent_id) for r in env.store.list_subagents(run.id, "audit")] == [
        (1, HUNTER),
        (2, None),
        (3, None),
    ]


COMPLETE = '{"run_status": "complete"}'
NOT_CLOSED = json.dumps({"run_status": "incomplete", "incomplete_reason": "open_work_not_closed"})


def ledger_state(
    statuses: Sequence[str],
    fingerprints: tuple[str, ...] = (),
    *,
    recorded: tuple[str, ...] = (),
    metadata: str = COMPLETE,
    architecture: bool = True,
    hunter: bool = False,
) -> Turn:
    """The main agent's reply that writes the whole output folder: a ledger with a unit for each
    status, a record for each fingerprint in `recorded`, the run state and, when asked, a hunter."""

    def turn(messages: Sequence[BaseMessage]) -> AIMessage:
        return output_writes(
            [needs_validation_record(fingerprint) for fingerprint in recorded],
            metadata,
            architecture=architecture,
            ledger=ledger_of(SCRIPTS, statuses, fingerprints),
            hunter=hunter,
        )

    return turn


def write_metadata(metadata: str) -> Turn:
    return lambda messages: calls(
        ("write_file", {"path": "/output/run-metadata.json", "content": metadata})
    )


def ledger_ids() -> list[str]:
    return [SCRIPTS.coverage_id(refs) for refs in UNIT_REFS]


def request_order(env: Env) -> list[str]:
    order = []
    for request in env.model.requests:
        kind = kind_of(request.messages)
        order.append("critic" if kind == "research" and is_critic(request.messages) else kind)
    return order


def open_work_of(env: Env, run: Run) -> dict[str, Any]:
    result = audit_result(env, run)
    assert result.open_work is not None
    return result.open_work.model_dump()


def test_work_left_in_an_incomplete_audit_goes_back_before_the_critic_runs(env: Env) -> None:
    open_fingerprint = FINGERPRINTS[0]
    env.script.main = [
        ledger_state(
            ["in_progress", "candidate"],
            (open_fingerprint,),
            metadata=incomplete_metadata(),
            hunter=True,
        ),
        stop,
        ledger_state(
            ["covered", "candidate"],
            (open_fingerprint,),
            recorded=(open_fingerprint,),
            metadata=incomplete_metadata(),
        ),
        stop,
    ]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [task, work] = muninn_messages(env, run)
    assert task == first_message(run)
    assert work.startswith("muninn read the output folder after you stopped")
    assert f"- {ledger_ids()[0]}: in_progress, agent {HUNTER}" in work
    assert f"- {open_fingerprint} (unit {ledger_ids()[1]})" in work
    assert "This is work round 1." in work
    order = request_order(env)
    assert order.count("critic") == 1
    assert order[-1] == "critic"
    assert order.count("main") == 4
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", OWN_REASON)
    assert open_work_of(env, run) == {
        "rounds": 1,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": [],
        "stale_report": False,
    }
    assert result.coverage_critic is not None
    assert result.coverage_critic.corrections == 0


def test_an_agent_that_closes_nothing_gets_two_work_messages_and_ends_as_it_wrote(
    env: Env,
) -> None:
    env.script.main = [
        ledger_state(
            ["in_progress", "candidate"],
            (FINGERPRINTS[0],),
            metadata=incomplete_metadata(),
            hunter=True,
        ),
        stop,
        stop,
        stop,
    ]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, first, second] = muninn_messages(env, run)
    assert "This is work round 1." in first
    assert "This is work round 2." in second
    assert first.replace("work round 1", "work round 2") == second
    assert len(env.requests("main")) == 4
    assert critic_requests(env) == []
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", OWN_REASON)
    assert result.coverage_critic is None
    assert open_work_of(env, run) == {
        "rounds": 2,
        "unfinished_units": 1,
        "unrecorded_fingerprints": 1,
        "missing": [],
        "stale_report": False,
    }


def test_a_complete_audit_whose_work_stays_open_is_told_to_end_as_incomplete(env: Env) -> None:
    env.script.main = [
        ledger_state(["in_progress"], hunter=True),
        stop,
        stop,
        stop,
        write_metadata(NOT_CLOSED),
        stop,
    ]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, first, second, last] = muninn_messages(env, run)
    assert "This is work round 1." in first
    assert "This is work round 2." in second
    assert last.startswith(
        "muninn read the output folder after you stopped, and after 2 work rounds this work "
        "is still open:"
    )
    assert f"- {ledger_ids()[0]}: in_progress, agent {HUNTER}" in last
    assert (
        "Set run_status in /output/run-metadata.json to incomplete with the incomplete_reason "
        "open_work_not_closed, name the work that is still open at the top of the report, "
        "then finish. muninn checks the output folder again after you stop."
    ) in last
    assert critic_requests(env) == []
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", "open_work_not_closed")
    assert open_work_of(env, run)["rounds"] == 2
    assert open_work_of(env, run)["unfinished_units"] == 1


def test_a_complete_audit_whose_work_stays_open_and_stays_complete_fails_the_node(
    env: Env,
) -> None:
    env.script.main = [ledger_state(["in_progress"], hunter=True), stop, stop, stop, stop]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.FAILED
    node = env.node(run)
    assert node.status is NodeStatus.FAILED
    assert node.error is not None
    assert "after 2 work rounds the output folder still showed 1 unit with no result" in node.error
    assert "did not end as incomplete with the reason open_work_not_closed" in node.error
    assert len(muninn_messages(env, run)) == 4
    assert critic_requests(env) == []
    assert env.store.read_node_result(run.id, "audit") is None


def test_a_complete_audit_that_closes_its_work_after_the_last_message_goes_on_to_the_critic(
    env: Env,
) -> None:
    env.script.main = [
        ledger_state(["in_progress"], hunter=True),
        stop,
        stop,
        stop,
        ledger_state(["covered"]),
        stop,
    ]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(muninn_messages(env, run)) == 4
    assert len(critic_requests(env)) == 1
    result = audit_result(env, run)
    assert result.run_status == "complete"
    assert open_work_of(env, run) == {
        "rounds": 2,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": [],
        "stale_report": False,
    }
    assert result.coverage_critic is not None
    assert result.coverage_critic.corrections == 0


def test_an_agent_that_closes_one_item_in_each_round_is_sent_three_work_messages_then_the_critic(
    env: Env,
) -> None:
    env.script.main = [
        ledger_state(["in_progress"] * 3, hunter=True),
        stop,
        ledger_state(["covered", "in_progress", "in_progress"]),
        stop,
        ledger_state(["covered", "covered", "in_progress"]),
        stop,
        ledger_state(["covered"] * 3),
        stop,
    ]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, first, second, third] = muninn_messages(env, run)
    assert "Units with no result (3):" in first
    assert "Units with no result (2):" in second
    assert "Units with no result (1):" in third
    assert "This is work round 3." in third
    order = request_order(env)
    assert order.count("critic") == 1
    assert order[-1] == "critic"
    result = audit_result(env, run)
    assert result.run_status == "complete"
    assert open_work_of(env, run)["rounds"] == 3


def test_an_agent_that_closes_one_item_and_opens_another_in_every_round_gets_ten_work_messages(
    env: Env,
) -> None:
    flipped = [
        ledger_state(
            ["in_progress" if round_number % 2 == 0 else "planned"], metadata=incomplete_metadata()
        )
        for round_number in range(10)
    ]
    env.script.main = [ledger_state(["planned"], metadata=incomplete_metadata(), hunter=True), stop]
    for turn in flipped:
        env.script.main += [turn, stop]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    messages = muninn_messages(env, run)
    assert len(messages) == 11
    assert "This is work round 10." in messages[-1]
    assert len(env.requests("main")) == 22
    assert critic_requests(env) == []
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", OWN_REASON)
    assert open_work_of(env, run) == {
        "rounds": 10,
        "unfinished_units": 1,
        "unrecorded_fingerprints": 0,
        "missing": [],
        "stale_report": False,
    }


def test_a_critic_correction_that_adds_a_planned_unit_gets_a_work_message_before_the_critic(
    env: Env,
) -> None:
    candidates = ["candidate", "candidate", "candidate"]
    env.script.main = [
        ledger_state(candidates, FINGERPRINTS, recorded=FINGERPRINTS, hunter=True),
        stop,
        ledger_state([*candidates, "planned"], FINGERPRINTS, recorded=FINGERPRINTS),
        stop,
        ledger_state([*candidates, "covered"], FINGERPRINTS, recorded=FINGERPRINTS),
        stop,
    ]
    env.script.critic = [critic_reply(missing=1), critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, correction, work] = muninn_messages(env, run)
    assert "coverage round 1 of 2" in correction
    assert f"- {ledger_ids()[3]}: planned" in work
    assert "This is work round 1." in work
    order = request_order(env)
    first, second = (n for n, kind in enumerate(order) if kind == "critic")
    assert order[first + 1 : second] == ["main"] * 4
    assert open_work_of(env, run)["rounds"] == 1
    coverage = audit_result(env, run).coverage_critic
    assert coverage is not None
    assert coverage.corrections == 1


def test_a_problem_found_after_a_work_round_goes_back_as_a_correction_and_the_rounds_go_on(
    env: Env,
) -> None:
    env.script.main = [
        ledger_state(["planned"], hunter=True),
        stop,
        ledger_state(["in_progress", "planned"], metadata="{"),
        stop,
        ledger_state(["covered"]),
        stop,
    ]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, work, correction] = muninn_messages(env, run)
    assert "This is work round 1." in work
    assert correction.startswith("muninn checked the output folder after you stopped")
    assert "This is correction 1 of 2" in correction
    assert open_work_of(env, run)["rounds"] == 1


def test_with_zero_rounds_a_complete_audit_with_an_unfinished_unit_gets_the_check_problem(
    env: Env,
) -> None:
    env.script.main = [ledger_state(["in_progress"], hunter=True), stop, stop]

    run = env.start(critic_rounds=0)

    assert run.status is RunStatus.FAILED
    [_, first, second] = muninn_messages(env, run)
    assert first.startswith("muninn checked the output folder after you stopped")
    assert f"Coverage ledger unit {ledger_ids()[0]} has status in_progress" in first
    assert "correction 1 of 2" in first
    assert "correction 2 of 2" in second
    assert not any("work round" in message for message in muninn_messages(env, run))


def test_with_zero_rounds_an_incomplete_audit_with_open_work_is_accepted_with_no_message(
    env: Env,
) -> None:
    env.script.main = [
        ledger_state(
            ["in_progress", "candidate"],
            (FINGERPRINTS[0],),
            metadata=incomplete_metadata(),
            architecture=False,
            hunter=True,
        )
    ]

    run = env.start(critic_rounds=0)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert muninn_messages(env, run) == [first_message(run)]
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    assert "open_work" not in saved
    assert "coverage_critic" not in saved


def test_in_gate_mode_a_ledger_naming_an_agent_nobody_started_still_goes_back_as_a_correction(
    env: Env,
) -> None:
    env.script.main = [
        lambda messages: unhunted_writes(architecture=True),
        stop,
        lambda messages: calls(hunt()),
        stop,
    ]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=1)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, correction] = muninn_messages(env, run)
    assert correction.startswith("muninn checked the output folder after you stopped")
    assert f"names agent_id {HUNTER}" in correction
    assert "This is correction 1 of 2" in correction
    assert "work round" not in correction
    assert open_work_of(env, run)["rounds"] == 0


def test_in_gate_mode_a_confirmed_record_that_stays_after_two_corrections_fails_the_node(
    env: Env,
) -> None:
    env.script.main = [
        lambda messages: output_writes(
            [confirmed_record(), needs_validation_record(), rejected_record()], architecture=True
        ),
        stop,
        stop,
    ]

    run = env.start(critic_rounds=1)

    assert run.status is RunStatus.FAILED
    node = env.node(run)
    assert node.error is not None
    assert "did not pass muninn's check" in node.error
    assert "confirmed record" in node.error
    assert len(muninn_messages(env, run)) == 3
    assert critic_requests(env) == []


def test_in_gate_mode_a_record_that_no_unit_lists_is_still_a_problem(env: Env) -> None:
    env.script.main = [
        ledger_state(["covered"], recorded=(FINGERPRINTS[0],), hunter=True),
        stop,
        ledger_state(["covered"]),
        stop,
    ]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=1)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, correction] = muninn_messages(env, run)
    assert FINGERPRINTS[0] in correction
    assert "no coverage ledger unit lists it" in correction
    assert "This is correction 1 of 2" in correction


def test_a_critic_that_is_clean_with_no_open_work_leaves_the_result_with_no_work_rounds(
    env: Env,
) -> None:
    env.script.main = [complete_writes]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert open_work_of(env, run) == {
        "rounds": 0,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": [],
        "stale_report": False,
    }
    assert muninn_messages(env, run) == [first_message(run)]


def test_the_last_critic_message_still_comes_after_work_that_was_opened_and_closed_in_between(
    env: Env,
) -> None:
    env.script.main = [
        complete_writes,
        stop,
        ledger_state(["candidate"] * 3 + ["planned"], FINGERPRINTS, recorded=FINGERPRINTS),
        stop,
        ledger_state(["candidate"] * 3 + ["covered"], FINGERPRINTS, recorded=FINGERPRINTS),
        stop,
        write_metadata(INCOMPLETE),
        stop,
    ]
    env.script.critic = [critic_reply(missing=1), critic_reply(missing=1)]

    run = env.start(critic_rounds=1)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, correction, work, last] = muninn_messages(env, run)
    assert "coverage round 1 of 1" in correction
    assert "This is work round 1." in work
    assert "coverage_critic_not_clean" in last
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", INCOMPLETE_REASON)
    assert open_work_of(env, run)["rounds"] == 1


def test_in_gate_mode_a_complete_audit_with_no_ledger_gets_it_as_open_work(env: Env) -> None:
    def no_ledger(messages: Sequence[BaseMessage]) -> AIMessage:
        return calls(
            ("write_file", {"path": "/output/run-metadata.json", "content": COMPLETE}),
            ("write_file", {"path": "/output/architecture.md", "content": ARCHITECTURE}),
            ("write_file", {"path": "/output/findings.json", "content": "[]"}),
            ("write_file", {"path": "/output/REPORT.md", "content": REPORT_TEXT}),
            spawn(HUNTER_PROMPT, agent_id=HUNTER),
        )

    env.script.main = [no_ledger, stop, stop, stop, write_metadata(NOT_CLOSED), stop]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [task, first, second, last] = muninn_messages(env, run)
    assert task == first_message(run)
    for message in (first, second):
        assert "- /output/coverage-ledger.json holds no coverage unit." in message
        assert "Seed /output/coverage-ledger.json with the coverage units" in message
        assert "muninn checked the output folder" not in message
    assert "This is work round 1." in first
    assert "This is work round 2." in second
    assert "open_work_not_closed" in last
    assert critic_requests(env) == []
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", "open_work_not_closed")
    assert result.coverage_critic is None
    assert open_work_of(env, run) == {
        "rounds": 2,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": ["coverage units"],
        "stale_report": False,
    }


def ledger_only(statuses: Sequence[str], fingerprints: tuple[str, ...] = ()) -> Turn:
    """The main agent's reply that changes the ledger and nothing else."""
    return lambda messages: calls(
        (
            "write_file",
            {
                "path": "/output/coverage-ledger.json",
                "content": ledger_of(SCRIPTS, statuses, fingerprints),
            },
        )
    )


def write_report(content: str = REPORT_TEXT) -> Turn:
    return lambda messages: calls(("write_file", {"path": "/output/REPORT.md", "content": content}))


def test_a_report_older_than_the_records_goes_back_and_a_new_report_closes_it(env: Env) -> None:
    env.script.main = [
        ledger_state(["in_progress"], hunter=True),
        stop,
        ledger_only(["covered"]),
        stop,
        write_report(),
        stop,
    ]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, first, second] = muninn_messages(env, run)
    assert f"- {ledger_ids()[0]}: in_progress, agent {HUNTER}" in first
    assert STALE_LINE not in first
    assert "This is work round 1." in first
    assert STALE_LINE in second
    assert REPORTS_STEP in second
    assert f"{REPORTS_STEP}\n- Finish again." in second
    assert "Units with no result" not in second
    assert MISSING_LINE not in second
    assert "This is work round 2." in second
    order = request_order(env)
    assert order.count("critic") == 1
    assert order[-1] == "critic"
    assert order.count("main") == 6
    result = audit_result(env, run)
    assert result.run_status == "complete"
    assert open_work_of(env, run) == {
        "rounds": 2,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": [],
        "stale_report": False,
    }


def test_an_audit_that_stops_with_no_report_gets_it_as_open_work_before_the_critic(
    env: Env,
) -> None:
    env.script.main = [
        lambda messages: output_writes(valid_records(), architecture=True, report=False),
        stop,
        write_report(),
        stop,
    ]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, work] = muninn_messages(env, run)
    assert MISSING_LINE in work
    assert STALE_LINE not in work
    assert f"{REPORTS_STEP}\n- Finish again." in work
    assert "Units with no result" not in work
    assert "This is work round 1." in work
    order = request_order(env)
    assert order.count("critic") == 1
    assert order[-1] == "critic"
    assert order.count("main") == 4
    assert open_work_of(env, run) == {
        "rounds": 1,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": [],
        "stale_report": False,
    }


def test_an_audit_that_never_writes_its_report_gets_two_work_messages_and_ends_as_it_wrote(
    env: Env,
) -> None:
    env.script.main = [
        lambda messages: output_writes(
            valid_records(), incomplete_metadata(), architecture=True, report=False
        ),
        stop,
        stop,
        stop,
    ]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, first, second] = muninn_messages(env, run)
    assert MISSING_LINE in first
    assert first.replace("work round 1", "work round 2") == second
    assert critic_requests(env) == []
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", OWN_REASON)
    assert open_work_of(env, run) == {
        "rounds": 2,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": ["REPORT.md"],
        "stale_report": False,
    }


def test_records_and_a_report_written_again_in_one_reply_need_no_further_work_message(
    env: Env,
) -> None:
    env.script.main = [
        ledger_state(["in_progress"], hunter=True),
        stop,
        ledger_state(["covered"]),
        stop,
    ]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, only] = muninn_messages(env, run)
    assert "This is work round 1." in only
    assert "REPORT.md" not in only.split("Do this:")[0]
    order = request_order(env)
    assert order.count("critic") == 1
    assert open_work_of(env, run)["rounds"] == 1
    assert open_work_of(env, run)["stale_report"] is False


def test_a_report_that_is_written_again_with_the_same_bytes_closes_the_item(env: Env) -> None:
    env.script.main = [
        ledger_state(["in_progress"], hunter=True),
        stop,
        ledger_only(["covered"]),
        stop,
        write_report(REPORT_TEXT),
        stop,
    ]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(muninn_messages(env, run)) == 3
    assert len(critic_requests(env)) == 1


def test_the_first_stop_never_finds_the_report_older_than_the_records(env: Env) -> None:
    env.script.main = [complete_writes]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert muninn_messages(env, run) == [first_message(run)]
    assert open_work_of(env, run)["stale_report"] is False


def test_a_report_that_is_never_written_again_gets_two_idle_rounds_and_ends_as_incomplete(
    env: Env,
) -> None:
    env.script.main = [
        ledger_state(["in_progress"], hunter=True),
        stop,
        ledger_only(["covered"]),
        stop,
        stop,
        stop,
        write_metadata(NOT_CLOSED),
        stop,
    ]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, unit, first, second, last] = muninn_messages(env, run)
    assert "This is work round 1." in unit
    assert STALE_LINE in first
    assert first.replace("work round 2", "work round 3") == second
    assert last.startswith(
        "muninn read the output folder after you stopped, and after 3 work rounds this work "
        "is still open:"
    )
    assert STALE_LINE in last
    assert critic_requests(env) == []
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", "open_work_not_closed")
    assert open_work_of(env, run) == {
        "rounds": 3,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": [],
        "stale_report": True,
    }


def test_a_complete_audit_whose_stale_report_stays_and_stays_complete_fails_the_node(
    env: Env,
) -> None:
    env.script.main = [
        ledger_state(["in_progress"], hunter=True),
        stop,
        ledger_only(["covered"]),
        stop,
        stop,
        stop,
        stop,
        stop,
    ]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.FAILED
    node = env.node(run)
    assert node.error is not None
    assert "a REPORT.md older than the records" in node.error
    assert "did not end as incomplete with the reason open_work_not_closed" in node.error
    assert env.store.read_node_result(run.id, "audit") is None


def test_a_critic_correction_that_changes_the_records_and_not_the_report_gets_a_work_message(
    env: Env,
) -> None:
    candidates = ["candidate", "candidate", "candidate"]
    env.script.main = [
        ledger_state(candidates, FINGERPRINTS, recorded=FINGERPRINTS, hunter=True),
        stop,
        ledger_only([*candidates, "covered"], FINGERPRINTS),
        stop,
        write_report(),
        stop,
    ]
    env.script.critic = [critic_reply(missing=1), critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, correction, work] = muninn_messages(env, run)
    assert "coverage round 1 of 2" in correction
    assert STALE_LINE in work
    assert "This is work round 1." in work
    order = request_order(env)
    first, second = (n for n, kind in enumerate(order) if kind == "critic")
    assert order[first + 1 : second] == ["main"] * 4
    assert open_work_of(env, run)["rounds"] == 1


def test_a_critic_correction_that_changes_a_field_of_a_unit_that_is_not_its_state_needs_no_report(
    env: Env,
) -> None:
    def unit_notes_changed(messages: Sequence[BaseMessage]) -> AIMessage:
        units = json.loads(ledger_of(SCRIPTS, ["candidate"] * 3, FINGERPRINTS))
        for unit in units:
            unit["unresolved"] = ["The parser limit is not known."]
        return calls(
            (
                "write_file",
                {
                    "path": "/output/coverage-ledger.json",
                    "content": SCRIPTS.sorted_ledger(json.dumps(units)),
                },
            )
        )

    candidates = ["candidate", "candidate", "candidate"]
    env.script.main = [
        ledger_state(candidates, FINGERPRINTS, recorded=FINGERPRINTS, hunter=True),
        stop,
        unit_notes_changed,
        stop,
    ]
    env.script.critic = [critic_reply(missing=1), critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, correction] = muninn_messages(env, run)
    assert "coverage round 1 of 2" in correction
    assert open_work_of(env, run)["rounds"] == 0
    assert open_work_of(env, run)["stale_report"] is False


def test_with_zero_rounds_an_audit_with_no_report_is_accepted_as_before(env: Env) -> None:
    env.script.main = [
        lambda messages: output_writes(valid_records(), architecture=True, report=False)
    ]

    run = env.start(critic_rounds=0)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert muninn_messages(env, run) == [first_message(run)]
    assert "REPORT.md" not in audit_result(env, run).files
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    assert "open_work" not in saved
    assert "coverage_critic" not in saved
    assert env.requests("main")[0].messages[0].text.endswith("No other code runs.")


def findings_only(records: list[dict[str, Any]], *, report: bool = False) -> Turn:
    writes = [("write_file", {"path": "/output/findings.json", "content": json.dumps(records)})]
    if report:
        writes.append(("write_file", {"path": "/output/REPORT.md", "content": REPORT_TEXT}))
    return lambda messages: calls(*writes)


CONFIRMED_RECORDS = [
    confirmed_record(FINGERPRINTS[0]),
    needs_validation_record(),
    rejected_record(),
]
UNCONFIRMED_RECORDS = [
    needs_validation_record(FINGERPRINTS[0]),
    needs_validation_record(),
    rejected_record(),
]


def test_a_report_older_than_records_changed_in_a_check_correction_goes_back_as_work(
    env: Env,
) -> None:
    env.script.main = [
        lambda messages: output_writes(CONFIRMED_RECORDS, architecture=True),
        stop,
        findings_only(UNCONFIRMED_RECORDS),
        stop,
        write_report(),
        stop,
    ]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, correction, work] = muninn_messages(env, run)
    assert correction.startswith("muninn checked the output folder after you stopped")
    assert "confirmed" in correction
    assert STALE_LINE in work
    assert f"{REPORTS_STEP}\n- Finish again." in work
    assert "This is work round 1." in work
    order = request_order(env)
    assert order.count("critic") == 1
    assert order[-1] == "critic"
    assert open_work_of(env, run) == {
        "rounds": 1,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": [],
        "stale_report": False,
    }


def test_a_check_correction_that_writes_the_report_again_needs_no_work_message(env: Env) -> None:
    env.script.main = [
        lambda messages: output_writes(CONFIRMED_RECORDS, architecture=True),
        stop,
        findings_only(UNCONFIRMED_RECORDS, report=True),
        stop,
    ]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, correction] = muninn_messages(env, run)
    assert correction.startswith("muninn checked the output folder after you stopped")
    assert len(critic_requests(env)) == 1
    assert open_work_of(env, run)["rounds"] == 0
    assert open_work_of(env, run)["stale_report"] is False


def test_a_report_that_muninns_last_message_made_the_agent_write_stays_stale(env: Env) -> None:
    def report_and_incomplete(messages: Sequence[BaseMessage]) -> AIMessage:
        return calls(
            ("write_file", {"path": "/output/REPORT.md", "content": REPORT_TEXT + "Open work.\n"}),
            ("write_file", {"path": "/output/run-metadata.json", "content": NOT_CLOSED}),
        )

    env.script.main = [
        ledger_state(["in_progress"], hunter=True),
        stop,
        ledger_only(["covered"]),
        stop,
        stop,
        stop,
        report_and_incomplete,
        stop,
    ]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, _, first, second, last] = muninn_messages(env, run)
    assert STALE_LINE in first
    assert STALE_LINE in second
    assert last.startswith("muninn read the output folder after you stopped, and after 3 work")
    assert critic_requests(env) == []
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", "open_work_not_closed")
    assert open_work_of(env, run) == {
        "rounds": 3,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": [],
        "stale_report": True,
    }


def test_a_report_written_in_reply_to_the_last_message_does_not_end_the_work_when_still_complete(
    env: Env,
) -> None:
    env.script.main = [
        ledger_state(["in_progress"], hunter=True),
        stop,
        ledger_only(["covered"]),
        stop,
        stop,
        stop,
        write_report(REPORT_TEXT + "Open work.\n"),
        stop,
    ]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.FAILED
    node = env.node(run)
    assert node.error is not None
    assert "a REPORT.md older than the records" in node.error
    assert critic_requests(env) == []
    assert env.store.read_node_result(run.id, "audit") is None


def test_a_ledger_seeded_after_the_work_message_needs_one_more_round_for_the_report(
    env: Env,
) -> None:
    def no_ledger(messages: Sequence[BaseMessage]) -> AIMessage:
        return calls(
            ("write_file", {"path": "/output/run-metadata.json", "content": COMPLETE}),
            ("write_file", {"path": "/output/architecture.md", "content": ARCHITECTURE}),
            ("write_file", {"path": "/output/findings.json", "content": "[]"}),
            ("write_file", {"path": "/output/REPORT.md", "content": REPORT_TEXT}),
            spawn(HUNTER_PROMPT, agent_id=HUNTER),
        )

    env.script.main = [no_ledger, stop, ledger_only(["covered"]), stop, write_report(), stop]
    env.script.critic = [critic_reply()]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, first, second] = muninn_messages(env, run)
    assert "- /output/coverage-ledger.json holds no coverage unit." in first
    assert f"{REPORTS_STEP}\n- Finish again." in first
    assert STALE_LINE in second
    assert "holds no coverage unit" not in second
    assert len(critic_requests(env)) == 1
    assert open_work_of(env, run)["rounds"] == 2


class ProviderError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"provider status {status_code}")
        self.status_code = status_code


def overloaded() -> ModelCallError:
    error = ModelCallError("the API returned status 503: overloaded")
    error.__cause__ = ProviderError(503)
    return error


def overloaded_turn(messages: Sequence[BaseMessage]) -> AIMessage:
    raise overloaded()


def failing_first(failures: int, then: Turn) -> Turn:
    left = [failures]

    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        if left[0] > 0:
            left[0] -= 1
            raise overloaded()
        return then(messages)

    return answer


def retry_lines(lines: Sequence[dict[str, Any]]) -> list[str]:
    return [line["content"] for line in lines if line["role"] == "retry"]


def test_a_503_in_the_main_conversation_is_tried_again_and_recorded_once(env: Env) -> None:
    env.script.main = [overloaded_turn, lambda messages: valid_output_writes()]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    lines = env.store.read_messages(run.id, "audit")
    [retry] = retry_lines(lines)
    assert "503" in retry
    assert "retry 1 of 5" in retry
    assert "5 s" in retry
    assert [line["role"] for line in lines[:4]] == ["system", "muninn", "retry", "assistant"]
    assert [line["role"] for line in lines].count("system") == 1
    assert muninn_messages(env, run) == [first_message(run)]
    assert env.sleeps == [5.0]
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    assert AuditOutput.from_json(saved).model_retries == 1


def test_a_run_with_no_retry_has_no_retry_line_and_saves_no_retry_count(env: Env) -> None:
    env.script.main = [lambda messages: valid_output_writes()]

    run = env.start()

    assert retry_lines(env.store.read_messages(run.id, "audit")) == []
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    assert "model_retries" not in saved
    assert env.sleeps == []


def test_a_main_conversation_that_keeps_failing_fails_the_node_with_the_last_error(
    env: Env,
) -> None:
    env.script.main = [overloaded_turn] * 6 + [lambda messages: valid_output_writes()]

    run = env.start()

    assert run.status is RunStatus.FAILED
    assert env.node(run).error == "the API returned status 503: overloaded"
    assert env.sleeps == [5.0, 10.0, 20.0, 40.0, 60.0]
    lines = env.store.read_messages(run.id, "audit")
    assert len(retry_lines(lines)) == 5
    assert [line["role"] for line in lines].count("assistant") == 0


def test_a_503_in_a_sub_agent_is_tried_again_and_counted_for_that_sub_agent_only(env: Env) -> None:
    once = failing_first(1, sub_answer)
    env.script.sub = lambda messages: (
        once(messages) if messages[1].text.startswith("UNIT-2") else sub_answer(messages)
    )
    env.script.main = [three_spawns, lambda messages: valid_output_writes(hunter=False)]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    talks = conversations(env, run)
    retried = {
        talks[record.number][1]["content"]: (record.model_retries, record.status)
        for record in env.store.list_subagents(run.id, "audit")
    }
    assert retried == {
        "UNIT-1 check the router": (0, SubagentStatus.DONE),
        "UNIT-2 check the store": (1, SubagentStatus.DONE),
        "UNIT-3 check the parser": (0, SubagentStatus.DONE),
    }
    [second] = [r for r in env.store.list_subagents(run.id, "audit") if r.model_retries]
    assert len(retry_lines(talks[second.number])) == 1
    assert second.model_calls == 1
    assert env.sleeps == [5.0]
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    assert "model_retries" not in saved


def test_a_sub_agent_that_keeps_failing_is_a_failed_sub_agent_with_its_retries(env: Env) -> None:
    env.script.sub = failing_first(6, sub_answer)
    env.script.main = [lambda messages: calls(spawn("UNIT-1 check")), stop]

    run = env.start(max_subagents=1)

    [record] = env.store.list_subagents(run.id, "audit")
    assert record.status is SubagentStatus.FAILED
    assert record.model_retries == 5
    assert record.error == "the API returned status 503: overloaded"


def failed_on_the_wire(transport_error: httpx2.TransportError) -> ModelCallError:
    sdk_error = openai.APIConnectionError(request=httpx2.Request("POST", "http://api.test/v1"))
    sdk_error.__cause__ = transport_error
    error = ModelCallError(f"API call failed: {sdk_error}")
    error.__cause__ = sdk_error
    return error


def failing_once_with(error: ModelCallError) -> Turn:
    failed: list[bool] = []

    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        if failed:
            return sub_answer(messages)
        failed.append(True)
        raise error

    return answer


MAY_HAVE_BEEN_BILLED = [
    failed_on_the_wire(httpx2.ReadTimeout("read timed out")),
    failed_on_the_wire(httpx2.ReadError("connection reset")),
    failed_on_the_wire(httpx2.RemoteProtocolError("server disconnected")),
]
NEVER_SENT = [
    failed_on_the_wire(httpx2.ConnectError("connection refused")),
    failed_on_the_wire(httpx2.ConnectTimeout("connect timed out")),
    failed_on_the_wire(httpx2.PoolTimeout("no free connection")),
    overloaded(),
]


@pytest.mark.parametrize(
    "failure",
    MAY_HAVE_BEEN_BILLED,
    ids=lambda error: type(error.__cause__.__cause__ or error.__cause__).__name__,
)
def test_a_failed_call_that_may_have_been_billed_stops_a_budgeted_run_before_the_next_request(
    env: Env, failure: ModelCallError
) -> None:
    env.script.main = [failing_once_with(failure), lambda messages: valid_output_writes()]

    run = env.start(budget=5.0)

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason is not None
    assert "cost" in run.stop_reason
    assert "unknown" in run.stop_reason
    assert env.script.main_calls == 1
    assert len(retry_lines(env.store.read_messages(run.id, "audit"))) == 1


@pytest.mark.parametrize(
    "failure",
    MAY_HAVE_BEEN_BILLED,
    ids=lambda error: type(error.__cause__.__cause__ or error.__cause__).__name__,
)
def test_a_call_that_may_have_been_billed_is_tried_again_with_no_budget_and_its_cost_is_unknown(
    env: Env, failure: ModelCallError
) -> None:
    env.script.main = [failing_once_with(failure), lambda messages: valid_output_writes()]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(retry_lines(env.store.read_messages(run.id, "audit"))) == 1
    assert env.node(run).cost_usd is None


@pytest.mark.parametrize(
    "failure",
    NEVER_SENT,
    ids=lambda error: type(error.__cause__.__cause__ or error.__cause__).__name__,
)
def test_a_failed_call_that_never_reached_the_provider_keeps_the_cost_known_and_the_budget_running(
    env: Env, failure: ModelCallError
) -> None:
    env.script.main = [failing_once_with(failure), lambda messages: valid_output_writes()]

    run = env.start(budget=5.0)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(retry_lines(env.store.read_messages(run.id, "audit"))) == 1
    assert env.node(run).cost_usd is not None


def test_a_sub_agent_call_that_may_have_been_billed_stops_a_budgeted_run(env: Env) -> None:
    env.script.sub = failing_once_with(MAY_HAVE_BEEN_BILLED[0])
    env.script.main = [lambda messages: calls(spawn("UNIT-1 check")), stop]

    run = env.start(max_subagents=1, budget=5.0)

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason is not None
    assert "unknown" in run.stop_reason


BROKEN_JSON = '{"verdict": "needs_validation", "evidence": {"file": "app.py", "line": 3}'
GOOD_JSON = '{"verdict": "needs_validation", "evidence": {"file": "app.py", "line": 3}}'


def refuse_constant(constant: str) -> object:
    raise ValueError(f"{constant} is not a JSON value")


def parser_message(reply: str) -> str:
    try:
        json.loads(reply, parse_constant=refuse_constant)
    except ValueError as error:
        return str(error)
    raise AssertionError("the reply parses")


def send_back_text(reply: str) -> str:
    return (
        f"muninn checked your reply: it is not valid JSON ({parser_message(reply)}). Your reply "
        "must be exactly one JSON value and nothing else, with no code fence and no text around "
        "it. Reply again with the corrected JSON only."
    )


def unparsed_line(reply: str) -> str:
    return (
        f"muninn: the reply below is not valid JSON: {parser_message(reply)}. muninn asked the "
        "sub-agent to correct it and did not get valid JSON."
    )


def replies_by_send_back(*replies: str) -> Turn:
    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        sent_back = sum(isinstance(message, HumanMessage) for message in messages) - 1
        return text(replies[min(sent_back, len(replies) - 1)])

    return answer


def spawn_once_then_finish() -> list[Turn]:
    return [
        lambda messages: calls(spawn("UNIT-1 check the router", agent_id=HUNTER)),
        lambda messages: valid_output_writes(hunter=False),
    ]


def main_reply_to_the_spawn(env: Env) -> str:
    [reply] = tool_outputs(env.requests("main")[1].messages)
    return reply.text


def sub_agent_lines(env: Env, run: Run) -> list[dict[str, Any]]:
    return conversations(env, run)[1]


def test_a_reply_that_lacks_its_last_brace_goes_back_and_the_main_agent_gets_the_fix(
    env: Env,
) -> None:
    env.script.sub = replies_by_send_back(BROKEN_JSON, GOOD_JSON)
    env.script.main = spawn_once_then_finish()

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert main_reply_to_the_spawn(env) == GOOD_JSON
    lines = sub_agent_lines(env, run)
    assert [line["role"] for line in lines] == [
        "system",
        "main",
        "assistant",
        "muninn",
        "assistant",
    ]
    assert lines[2]["content"] == BROKEN_JSON
    assert lines[3]["content"] == send_back_text(BROKEN_JSON)
    assert lines[4]["content"] == GOOD_JSON
    [record] = env.store.list_subagents(run.id, "audit")
    assert (record.send_backs, record.model_calls, record.status) == (
        1,
        2,
        SubagentStatus.DONE,
    )
    sent = env.requests("research")[1].messages[-1]
    assert isinstance(sent, HumanMessage)
    assert sent.text == send_back_text(BROKEN_JSON)


def test_a_reply_that_never_parses_reaches_the_main_agent_after_two_send_backs(env: Env) -> None:
    env.script.sub = replies_by_send_back(BROKEN_JSON)
    env.script.main = spawn_once_then_finish()

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert main_reply_to_the_spawn(env) == f"{unparsed_line(BROKEN_JSON)}\n\n{BROKEN_JSON}"
    assert len(env.requests("research")) == 3
    lines = sub_agent_lines(env, run)
    assert [line["role"] for line in lines].count("muninn") == 2
    [record] = env.store.list_subagents(run.id, "audit")
    assert (record.send_backs, record.model_calls) == (2, 3)


def test_a_reply_fixed_by_the_second_send_back_goes_on_without_muninns_line(env: Env) -> None:
    env.script.sub = replies_by_send_back(BROKEN_JSON, BROKEN_JSON + "}}", GOOD_JSON)
    env.script.main = spawn_once_then_finish()

    run = env.start()

    assert main_reply_to_the_spawn(env) == GOOD_JSON
    [record] = env.store.list_subagents(run.id, "audit")
    assert record.send_backs == 2


@pytest.mark.parametrize(
    "reply",
    [
        "I read app.py and found nothing.",
        "",
        "[note] nothing in app.py, see {config}",
        "[1, 2",
        "```python\nprint(1)\n```\nThe handler prints and returns.",
        '```js\n{ "a": 1, }\n```\nThe handler returns an object.',
        "```python\n{'a': 1}\n```\nThe handler returns a dict.",
        '```jsonc\n{"a": 1, // note\n}\n```\nThe handler returns an object.',
    ],
)
def test_a_reply_in_prose_goes_on_unchanged_with_no_extra_model_call(env: Env, reply: str) -> None:
    env.script.sub = replies_by_send_back(reply)
    env.script.main = spawn_once_then_finish()

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert main_reply_to_the_spawn(env) == reply
    assert len(env.requests("research")) == 1
    [record] = env.store.list_subagents(run.id, "audit")
    assert record.send_backs == 0


def test_prose_around_a_json_value_goes_on_unchanged(env: Env) -> None:
    reply = f"Here is my verdict: {GOOD_JSON} Hope that helps."
    env.script.sub = replies_by_send_back(reply)
    env.script.main = spawn_once_then_finish()

    run = env.start()

    assert main_reply_to_the_spawn(env) == reply
    assert len(env.requests("research")) == 1
    [record] = env.store.list_subagents(run.id, "audit")
    assert record.send_backs == 0


@pytest.mark.parametrize("reply", [GOOD_JSON, f"\n  {GOOD_JSON}\n", "[1, 2, 3]", "[]"])
def test_a_reply_that_is_one_valid_json_value_goes_on_unchanged(env: Env, reply: str) -> None:
    env.script.sub = replies_by_send_back(reply)
    env.script.main = spawn_once_then_finish()

    run = env.start()

    assert main_reply_to_the_spawn(env) == reply
    assert len(env.requests("research")) == 1
    [record] = env.store.list_subagents(run.id, "audit")
    assert record.send_backs == 0


@pytest.mark.parametrize(
    "broken",
    [
        BROKEN_JSON,
        f"\n\n   {BROKEN_JSON}",
        f"{GOOD_JSON}\nand more",
        "{}}",
    ],
)
def test_a_reply_that_begins_with_a_json_value_and_does_not_parse_is_sent_back(
    env: Env, broken: str
) -> None:
    env.script.sub = replies_by_send_back(broken, GOOD_JSON)
    env.script.main = spawn_once_then_finish()

    run = env.start()

    assert main_reply_to_the_spawn(env) == GOOD_JSON
    assert sub_agent_lines(env, run)[3]["content"] == send_back_text(broken)


@pytest.mark.parametrize("fenced", [f"```json\n{BROKEN_JSON}\n```", f"  ```\n{BROKEN_JSON}\n```\n"])
def test_a_reply_in_a_code_fence_whose_text_does_not_parse_is_sent_back(
    env: Env, fenced: str
) -> None:
    env.script.sub = replies_by_send_back(fenced, GOOD_JSON)
    env.script.main = spawn_once_then_finish()

    run = env.start()

    assert main_reply_to_the_spawn(env) == GOOD_JSON
    assert sub_agent_lines(env, run)[3]["content"] == send_back_text(fenced)
    [record] = env.store.list_subagents(run.id, "audit")
    assert record.send_backs == 1


@pytest.mark.parametrize("tag", ["JSON", "Json"])
def test_a_code_fence_tagged_json_in_any_case_is_sent_back(env: Env, tag: str) -> None:
    fenced = f"```{tag}\n{BROKEN_JSON}\n```"
    env.script.sub = replies_by_send_back(fenced, GOOD_JSON)
    env.script.main = spawn_once_then_finish()

    run = env.start()

    assert main_reply_to_the_spawn(env) == GOOD_JSON
    [record] = env.store.list_subagents(run.id, "audit")
    assert record.send_backs == 1


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_a_reply_with_a_constant_that_json_does_not_have_is_sent_back(
    env: Env, constant: str
) -> None:
    broken = f'{{"verdict": "needs_validation", "line": {constant}}}'
    env.script.sub = replies_by_send_back(broken, GOOD_JSON)
    env.script.main = spawn_once_then_finish()

    run = env.start()

    assert main_reply_to_the_spawn(env) == GOOD_JSON
    assert sub_agent_lines(env, run)[3]["content"] == send_back_text(broken)
    assert parser_message(broken) == f"{constant} is not a JSON value"


@pytest.mark.parametrize(
    "second",
    ["", "I cannot help with that.", f"Here is the fix: {GOOD_JSON} Hope that helps.", "[note] x"],
)
def test_a_reply_after_a_send_back_must_be_one_json_value_whatever_it_begins_with(
    env: Env, second: str
) -> None:
    env.script.sub = replies_by_send_back(BROKEN_JSON, second, GOOD_JSON)
    env.script.main = spawn_once_then_finish()

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert main_reply_to_the_spawn(env) == GOOD_JSON
    [record] = env.store.list_subagents(run.id, "audit")
    assert (record.send_backs, record.model_calls) == (2, 3)
    assert sub_agent_lines(env, run)[5]["content"] == send_back_text(second)


@pytest.mark.parametrize("second", ["", "I cannot help with that."])
def test_a_reply_that_is_still_not_json_after_both_send_backs_gets_muninns_line(
    env: Env, second: str
) -> None:
    env.script.sub = replies_by_send_back(BROKEN_JSON, second)
    env.script.main = spawn_once_then_finish()

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert main_reply_to_the_spawn(env) == f"{unparsed_line(second)}\n\n{second}"
    [record] = env.store.list_subagents(run.id, "audit")
    assert (record.send_backs, record.model_calls) == (2, 3)


def failing_after_the_first_reply(first: str) -> Turn:
    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        if sum(isinstance(message, HumanMessage) for message in messages) == 1:
            return text(first)
        raise ModelCallError("API call failed: overloaded")

    return answer


def test_a_failed_send_back_call_gives_the_main_agent_the_reply_the_sub_agent_had(
    env: Env,
) -> None:
    env.script.sub = failing_after_the_first_reply(BROKEN_JSON)
    env.script.main = spawn_once_then_finish()

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert main_reply_to_the_spawn(env) == f"{unparsed_line(BROKEN_JSON)}\n\n{BROKEN_JSON}"
    [record] = env.store.list_subagents(run.id, "audit")
    assert record.status is SubagentStatus.DONE
    assert record.send_backs == 1


def test_a_critic_reply_in_a_code_fence_survives_a_failed_send_back_call(env: Env) -> None:
    fenced = f"```json\n{critic_reply()}\n```"
    env.script.critic = [fenced, ModelCallError("API call failed: overloaded")]
    env.script.main = [complete_writes]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(critic_requests(env)) == 1
    [_hunter, critic] = env.store.list_subagents(run.id, "audit")
    assert critic.status is SubagentStatus.DONE


def test_a_send_back_keeps_the_notes_about_the_attachments_before_muninns_line(env: Env) -> None:
    env.script.sub = replies_by_send_back(BROKEN_JSON)
    env.script.main = [
        lambda messages: calls(
            spawn(
                "UNIT-1 check",
                agent_id=HUNTER,
                attachments=[{"path": "/target", "start_line": 1}],
            )
        ),
        lambda messages: valid_output_writes(hunter=False),
    ]

    env.start()

    lines = main_reply_to_the_spawn(env).split("\n")
    assert lines[0].startswith("muninn: ")
    assert lines[1] == unparsed_line(BROKEN_JSON)
    assert lines[-1] == BROKEN_JSON


def test_the_budget_is_checked_before_each_send_back(env: Env) -> None:
    env.script.sub = replies_by_send_back(BROKEN_JSON, GOOD_JSON)
    env.script.main = spawn_once_then_finish()

    run = env.start(budget=0.20)

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason is not None
    assert run.stop_reason.startswith("budget of $0.20 reached")
    assert len(env.requests("research")) == 1
    assert len(env.requests("main")) == 1
    [record] = env.store.list_subagents(run.id, "audit")
    assert record.status is SubagentStatus.FAILED


def test_a_send_back_runs_inside_a_budget_that_still_has_room(env: Env) -> None:
    env.script.sub = replies_by_send_back(BROKEN_JSON, GOOD_JSON)
    env.script.main = spawn_once_then_finish()

    run = env.start(budget=5.0)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(env.requests("research")) == 2
    assert env.node(run).cost_usd == pytest.approx(priced(env.model.requests, "scripted"))


def test_a_sub_agent_that_needed_no_send_back_is_counted_as_zero(env: Env) -> None:
    env.script.main = spawn_once_then_finish()

    run = env.start()

    [record] = env.store.list_subagents(run.id, "audit")
    assert record.send_backs == 0
    assert "muninn" not in [line["role"] for line in sub_agent_lines(env, run)]


def test_a_critic_reply_that_does_not_parse_goes_back_to_the_critic(env: Env) -> None:
    clean = critic_reply()
    env.script.critic = [clean[:-1], clean]
    env.script.main = [complete_writes]

    run = env.start(critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(critic_requests(env)) == 2
    [hunter, critic] = env.store.list_subagents(run.id, "audit")
    assert (hunter.send_backs, critic.send_backs) == (0, 1)


LEDGER_TOOL_NAMES = (
    "ledger_overview",
    "add_units",
    "apply_reply",
    "update_unit",
    "reassign_unit",
    "put_record",
    "remove_record",
)
KEPT_TOOLS = (
    *READ_TOOLS,
    "write_file",
    "edit_file",
    "validate_coverage_ledger",
    "validate_findings",
    "coverage_id",
    *LEDGER_TOOL_NAMES,
    "spawn_subagent",
    "verify_candidates",
    "verify_records",
)


def seed_with_tools(messages: Sequence[BaseMessage]) -> AIMessage:
    return calls(
        (
            "write_file",
            {"path": "/output/coverage-ledger.json", "content": "[]"},
        ),
        ("add_units", {"units": [new_unit_arguments(refs) for refs in ALL_REFS]}),
        spawn(HUNTER_PROMPT, agent_id=HUNTER),
    )


def hunt_with_tools(messages: Sequence[BaseMessage]) -> AIMessage:
    source = {
        "agent_id": HUNTER,
        "reviewed_paths": ["src/router.ts"],
        "invariant": "The route checks object ownership.",
        "method": "source",
        "result": "The owner check applies before the update.",
        "artifact": None,
    }
    return calls(
        *[
            (
                "update_unit",
                {
                    "unit": f"u{number}",
                    "fields": {
                        "status": "candidate",
                        "agent_id": HUNTER,
                        "reviewed_paths": ["src/router.ts"],
                        "local_checks": [source],
                        "result_fingerprints": [fingerprint],
                    },
                },
            )
            for number, fingerprint in enumerate(FINGERPRINTS, 1)
        ]
    )


def record_with_tools(messages: Sequence[BaseMessage]) -> AIMessage:
    return calls(
        *[("put_record", {"record": record}) for record in valid_records()],
        (
            "write_file",
            {"path": "/output/run-metadata.json", "content": '{"run_status": "complete"}'},
        ),
    )


def test_with_muninn_bookkeeping_the_main_agent_has_the_ledger_tools_and_a_notice(
    env: Env,
) -> None:
    env.script.main = [lambda messages: calls(("ledger_overview", {}))]

    env.start(bookkeeping="muninn")

    [first, *_] = env.requests("main")
    assert first.tools == KEPT_TOOLS
    [system] = [m for m in first.messages if isinstance(m, SystemMessage)]
    assert system.text == MAIN_INSTRUCTIONS.format(skill=SKILL, limit=4) + BOOKKEEPING_NOTICE


def test_with_agent_bookkeeping_the_instructions_have_no_notice(env: Env) -> None:
    env.script.main = [lambda messages: valid_output_writes()]

    env.start(bookkeeping="agent")

    [system] = [m for m in env.requests("main")[0].messages if isinstance(m, SystemMessage)]
    assert system.text == MAIN_INSTRUCTIONS.format(skill=SKILL, limit=4)
    assert env.requests("main")[0].tools == MAIN_TOOLS


def test_a_run_with_muninn_bookkeeping_ends_with_the_files_its_tools_made(env: Env) -> None:
    env.script.main = [seed_with_tools, hunt_with_tools, record_with_tools]

    run = env.start(bookkeeping="muninn")

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    result = AuditOutput.from_json(saved)
    assert result.records == {"confirmed": 0, "needs_validation": 2, "rejected": 1}
    assert result.files == ["coverage-ledger.json", "findings.json", "run-metadata.json"]
    outputs = [output.text for output in tool_outputs(env.requests("main")[1].messages)]
    [add] = [text for text in outputs if text.startswith("added")]
    [refused] = [text for text in outputs if text.startswith("error:")]
    assert "add_units" in refused
    assert "u1" in add
    handles = env.store.node_handles(run.id, "audit")
    assert json.loads(handles.read_text(encoding="utf-8"))["units"]
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    assert not (output / handles.name).exists()


def test_a_second_start_of_the_node_forgets_the_handles(env: Env) -> None:
    env.script.main = [seed_with_tools, lambda messages: calls(("ledger_overview", {}))]
    run = env.start(bookkeeping="muninn")
    handles = env.store.node_handles(run.id, "audit")
    before = json.loads(handles.read_text(encoding="utf-8"))["units"]
    env.script.main_calls = 0
    env.script.main = [
        lambda messages: calls(("write_file", {"path": "/output/REPORT.md", "content": "x"}))
    ]

    env.engine().resume(run.id)

    assert before
    assert not handles.exists()


def seed_units_with_tools(messages: Sequence[BaseMessage]) -> AIMessage:
    return calls(
        ("add_units", {"units": [new_unit_arguments(refs) for refs in ALL_REFS]}),
        spawn(HUNTER_PROMPT, agent_id=HUNTER),
    )


def hunt_without_candidates(messages: Sequence[BaseMessage]) -> AIMessage:
    source = {
        "agent_id": HUNTER,
        "reviewed_paths": ["src/router.ts"],
        "invariant": "The route checks object ownership.",
        "method": "source",
        "result": "The owner check applies before the update.",
        "artifact": None,
    }
    return calls(
        *[
            (
                "update_unit",
                {
                    "unit": f"u{number}",
                    "fields": {
                        "status": "covered",
                        "agent_id": HUNTER,
                        "reviewed_paths": ["src/router.ts"],
                        "local_checks": [source],
                    },
                },
            )
            for number in range(1, len(ALL_REFS) + 1)
        ],
        (
            "write_file",
            {"path": "/output/run-metadata.json", "content": '{"run_status": "complete"}'},
        ),
    )


def test_an_audit_with_no_candidate_ends_complete_with_muninn_bookkeeping(env: Env) -> None:
    env.script.main = [seed_units_with_tools, hunt_without_candidates]

    run = env.start(bookkeeping="muninn")

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    result = AuditOutput.from_json(saved)
    assert result.run_status == "complete"
    assert result.records == {"confirmed": 0, "needs_validation": 0, "rejected": 0}
    assert result.findings is not None
    assert result.findings.passed
    assert result.files == ["coverage-ledger.json", "findings.json", "run-metadata.json"]
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    assert json.loads((output / "findings.json").read_text(encoding="utf-8")) == []


def test_a_rerun_from_a_later_node_keeps_the_handles_of_the_audit_node(env: Env) -> None:
    env.script.main = [seed_with_tools, hunt_with_tools, record_with_tools]
    env.model.answer = lambda messages: {"findings": []}
    flow = env.flow(4, None, REPORT_NODE, bookkeeping="muninn")
    run = env.engine().start(env.project, flow)
    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    main_calls = len(env.requests("main"))

    again = env.engine().rerun(run.id, flow, "report")

    assert again.status is RunStatus.SUCCEEDED, again.stop_reason
    assert len(env.requests("main")) == main_calls
    before = env.store.node_handles(run.id, "audit")
    after = env.store.node_handles(again.id, "audit")
    assert before.is_file()
    assert after.read_text(encoding="utf-8") == before.read_text(encoding="utf-8")


SCRIPTS = NodeSkillScripts(skill_path("security-audit"))
UNIT_IDS = [SCRIPTS.coverage_id(refs) for refs in ALL_REFS]
OPEN_END = json.dumps({"run_status": "incomplete", "incomplete_reason": "a test stops here"})


def seeded_three(messages: Sequence[BaseMessage]) -> AIMessage:
    return calls(("add_units", {"units": [new_unit_arguments(refs) for refs in ALL_REFS]}))


def hunting(agent: str, indexes: str, units: list[str] | None) -> Turn:
    extra: dict[str, Any] = {} if units is None else {"units": units}
    return lambda messages: calls(spawn(f"HUNT {agent} {indexes}", agent_id=agent, **extra))


def stops_open(messages: Sequence[BaseMessage]) -> AIMessage:
    return calls(("write_file", {"path": "/output/run-metadata.json", "content": OPEN_END}))


def hunter_text(agent: str, indexes: str, **change: Any) -> str:
    wanted = [int(index) for index in indexes.split(",") if index]
    entries = [{**hunter_entry(UNIT_IDS[i], agent_id=agent), **change} for i in wanted]
    return json.dumps(hunter_reply(entries))


def hunter_sub(messages: Sequence[BaseMessage]) -> AIMessage:
    _, agent, indexes = messages[1].text.splitlines()[0].split()
    return text(hunter_text(agent, indexes))


def ledger_of_run(env: Env, run: Run) -> dict[str, dict[str, Any]]:
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    units = json.loads((output / "coverage-ledger.json").read_text(encoding="utf-8"))
    return {unit["coverage_id"]: unit for unit in units}


def tool_reply(env: Env, call_number: int) -> str:
    return tool_outputs(env.requests("main")[call_number].messages)[-1].text


def test_units_of_spawn_are_in_progress_while_the_sub_agent_runs(env: Env) -> None:
    seen: list[dict[str, Any]] = []

    def sub(messages: Sequence[BaseMessage]) -> AIMessage:
        ledger = json.loads((env.running_output() / "coverage-ledger.json").read_text("utf-8"))
        seen.append({unit["coverage_id"]: unit for unit in ledger})
        return hunter_sub(messages)

    env.script.sub = sub
    env.script.main = [seeded_three, hunting("hunter-1", "0,1", ["u1", "u2"]), stops_open]

    env.start(bookkeeping="muninn")

    [during] = seen
    for coverage_id in UNIT_IDS[:2]:
        assert (during[coverage_id]["status"], during[coverage_id]["agent_id"]) == (
            "in_progress",
            "hunter-1",
        )
    assert during[UNIT_IDS[2]]["status"] == "planned"


def test_the_reply_is_applied_when_the_sub_agent_returns_and_the_main_agent_gets_a_summary(
    env: Env,
) -> None:
    env.script.sub = hunter_sub
    env.script.main = [seeded_three, hunting("hunter-1", "0,1", ["u1", UNIT_IDS[1]]), stops_open]

    run = env.start(bookkeeping="muninn")

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    ledger = ledger_of_run(env, run)
    for coverage_id in UNIT_IDS[:2]:
        assert ledger[coverage_id]["status"] == "covered"
        assert ledger[coverage_id]["agent_id"] == "hunter-1"
        assert ledger[coverage_id]["local_checks"][0]["agent_id"] == "hunter-1"
    assert ledger[UNIT_IDS[2]]["status"] == "planned"
    reply = tool_reply(env, 2)
    assert "u1 covered" in reply
    assert "u2 covered" in reply
    assert "/replies/hunter-1.json" in reply
    assert "The owner check applies before the update." not in reply
    kept = env.store.node_bookkeeping(run.id, "audit") / "replies" / "hunter-1.json"
    assert kept.read_text(encoding="utf-8") == json.dumps(
        json.loads(hunter_text("hunter-1", "0,1")), indent=2, ensure_ascii=False
    )


def test_a_unit_that_is_not_planned_refuses_the_spawn_and_the_agent_id_stays_free(
    env: Env,
) -> None:
    env.script.sub = hunter_sub
    env.script.main = [
        seeded_three,
        hunting("hunter-1", "0", ["u1"]),
        hunting("hunter-2", "0", ["u1"]),
        hunting("hunter-2", "1", ["u2"]),
        stops_open,
    ]

    run = env.start(bookkeeping="muninn")

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    refused = tool_reply(env, 3)
    assert refused.startswith("error: no sub-agent started:")
    assert "u1" in refused
    assert "planned" in refused
    assert len(env.requests("research")) == 2
    ledger = ledger_of_run(env, run)
    assert ledger[UNIT_IDS[0]]["agent_id"] == "hunter-1"
    assert ledger[UNIT_IDS[1]]["agent_id"] == "hunter-2"


@pytest.mark.parametrize(
    ("units", "why"),
    [
        (["u9"], "u9"),
        (["u1", "u1"], "twice"),
        (["u1", UNIT_IDS[0]], "twice"),
        (["nothing"], "nothing"),
    ],
)
def test_units_that_name_no_unit_or_the_same_unit_twice_start_no_sub_agent(
    env: Env, units: list[str], why: str
) -> None:
    env.script.sub = hunter_sub
    env.script.main = [seeded_three, hunting("hunter-1", "0", units), stops_open]

    run = env.start(bookkeeping="muninn")

    reply = tool_reply(env, 2)
    assert reply.startswith("error: no sub-agent started:")
    assert why in reply
    assert env.requests("research") == []
    assert all(unit["status"] == "planned" for unit in ledger_of_run(env, run).values())


def test_units_without_an_agent_id_start_no_sub_agent(env: Env) -> None:
    env.script.sub = hunter_sub
    env.script.main = [
        seeded_three,
        lambda messages: calls(spawn("HUNT x 0", units=["u1"])),
        stops_open,
    ]

    run = env.start(bookkeeping="muninn")

    reply = tool_reply(env, 2)
    assert reply.startswith("error: no sub-agent started:")
    assert "agent_id" in reply
    assert env.requests("research") == []
    assert ledger_of_run(env, run)[UNIT_IDS[0]]["status"] == "planned"


def test_a_reply_that_misses_a_unit_goes_back_to_the_sub_agent_and_the_fix_is_applied(
    env: Env,
) -> None:
    env.script.sub = replies_by_send_back(
        hunter_text("hunter-1", "0"), hunter_text("hunter-1", "0,1")
    )
    env.script.main = [seeded_three, hunting("hunter-1", "0,1", ["u1", "u2"]), stops_open]

    run = env.start(bookkeeping="muninn")

    ledger = ledger_of_run(env, run)
    assert [ledger[coverage_id]["status"] for coverage_id in UNIT_IDS[:2]] == ["covered"] * 2
    [record] = env.store.list_subagents(run.id, "audit")
    assert (record.send_backs, record.model_calls) == (1, 2)
    [sent] = [m for m in env.requests("research")[1].messages if isinstance(m, HumanMessage)][1:]
    assert sent.text.startswith("muninn checked your reply")
    assert UNIT_IDS[1] in sent.text
    assert "missing" in sent.text
    assert "u1 covered" in tool_reply(env, 2)


def test_a_reply_that_adds_a_unit_it_was_not_given_goes_back_too(env: Env) -> None:
    env.script.sub = replies_by_send_back(
        hunter_text("hunter-1", "0,2"), hunter_text("hunter-1", "0")
    )
    env.script.main = [seeded_three, hunting("hunter-1", "0", ["u1"]), stops_open]

    run = env.start(bookkeeping="muninn")

    [record] = env.store.list_subagents(run.id, "audit")
    assert record.send_backs == 1
    [sent] = [m for m in env.requests("research")[1].messages if isinstance(m, HumanMessage)][1:]
    assert UNIT_IDS[2] in sent.text
    assert "not assigned" in sent.text
    ledger = ledger_of_run(env, run)
    assert ledger[UNIT_IDS[2]]["status"] == "planned"


def test_a_unit_that_breaks_the_validator_goes_back_to_the_sub_agent(env: Env) -> None:
    bad = hunter_text("hunter-1", "0,1", unresolved=["An open fact."])
    env.script.sub = replies_by_send_back(bad, hunter_text("hunter-1", "0,1"))
    env.script.main = [seeded_three, hunting("hunter-1", "0,1", ["u1", "u2"]), stops_open]

    run = env.start(bookkeeping="muninn")

    [record] = env.store.list_subagents(run.id, "audit")
    assert record.send_backs == 1
    [sent] = [m for m in env.requests("research")[1].messages if isinstance(m, HumanMessage)][1:]
    assert "unresolved" in sent.text
    ledger = ledger_of_run(env, run)
    assert [ledger[coverage_id]["status"] for coverage_id in UNIT_IDS[:2]] == ["covered"] * 2


def test_a_unit_that_is_still_wrong_after_two_send_backs_goes_back_to_planned(env: Env) -> None:
    first = json.loads(hunter_text("hunter-1", "0,1"))
    first["units"][1]["unresolved"] = ["An open fact."]
    env.script.sub = replies_by_send_back(json.dumps(first))
    env.script.main = [seeded_three, hunting("hunter-1", "0,1", ["u1", "u2"]), stops_open]

    run = env.start(bookkeeping="muninn")

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    ledger = ledger_of_run(env, run)
    assert ledger[UNIT_IDS[0]]["status"] == "covered"
    back = ledger[UNIT_IDS[1]]
    assert (back["status"], back["agent_id"], back["local_checks"]) == ("planned", None, [])
    [record] = env.store.list_subagents(run.id, "audit")
    assert (record.send_backs, record.model_calls) == (2, 3)
    reply = tool_reply(env, 2)
    assert any(line.startswith("u2") and "planned" in line for line in reply.splitlines())
    assert "u1 covered" in reply


def test_a_reply_that_never_names_the_units_puts_them_all_back_to_planned(env: Env) -> None:
    env.script.sub = replies_by_send_back("The router looks fine to me.")
    env.script.main = [seeded_three, hunting("hunter-1", "0,1", ["u1", "u2"]), stops_open]

    run = env.start(bookkeeping="muninn")

    ledger = ledger_of_run(env, run)
    for coverage_id in UNIT_IDS[:2]:
        assert (ledger[coverage_id]["status"], ledger[coverage_id]["agent_id"]) == (
            "planned",
            None,
        )
    [record] = env.store.list_subagents(run.id, "audit")
    assert record.send_backs == 2
    reply = tool_reply(env, 2)
    assert "u1" in reply
    assert "u2" in reply
    assert "planned" in reply
    kept = env.store.node_bookkeeping(run.id, "audit") / "replies" / "hunter-1.md"
    assert kept.read_text(encoding="utf-8") == "The router looks fine to me."


def test_send_backs_for_json_and_for_the_units_share_one_count(env: Env) -> None:
    env.script.sub = replies_by_send_back(
        BROKEN_JSON, hunter_text("hunter-1", "0"), hunter_text("hunter-1", "0,1")
    )
    env.script.main = [seeded_three, hunting("hunter-1", "0,1", ["u1", "u2"]), stops_open]

    run = env.start(bookkeeping="muninn")

    [record] = env.store.list_subagents(run.id, "audit")
    assert (record.send_backs, record.model_calls) == (2, 3)
    ledger = ledger_of_run(env, run)
    assert [ledger[coverage_id]["status"] for coverage_id in UNIT_IDS[:2]] == ["covered"] * 2


def test_the_units_of_a_sub_agent_that_fails_go_back_to_planned(env: Env) -> None:
    env.script.sub = failing_first(6, hunter_sub)
    env.script.main = [seeded_three, hunting("hunter-1", "0,1", ["u1", "u2"]), stops_open]

    run = env.start(bookkeeping="muninn")

    [record] = env.store.list_subagents(run.id, "audit")
    assert record.status is SubagentStatus.FAILED
    ledger = ledger_of_run(env, run)
    for coverage_id in UNIT_IDS[:2]:
        assert (ledger[coverage_id]["status"], ledger[coverage_id]["agent_id"]) == (
            "planned",
            None,
        )
    reply = tool_reply(env, 2)
    assert reply.startswith("error: the sub-agent failed")
    assert "planned" in reply


def test_the_units_of_a_sub_agent_that_stops_the_run_on_a_usage_limit_go_back_to_planned(
    env: Env,
) -> None:
    def limited(messages: Sequence[BaseMessage]) -> AIMessage:
        raise UsageLimitError("usage limit reached")

    env.script.sub = limited
    env.script.main = [seeded_three, hunting("hunter-1", "0,1", ["u1", "u2"])]

    run = env.start(bookkeeping="muninn")

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason == "usage limit reached"
    ledger = ledger_of_run(env, run)
    for coverage_id in UNIT_IDS[:2]:
        assert (ledger[coverage_id]["status"], ledger[coverage_id]["agent_id"]) == (
            "planned",
            None,
        )


def test_a_sub_agent_without_units_is_not_applied_until_the_main_agent_asks(env: Env) -> None:
    env.script.sub = hunter_sub
    env.script.main = [
        seeded_three,
        hunting("hunter-1", "0,1", None),
        lambda messages: calls(("apply_reply", {"agent_id": "hunter-1"})),
        stops_open,
    ]

    run = env.start(bookkeeping="muninn")

    assert tool_reply(env, 2) == hunter_text("hunter-1", "0,1")
    assert tool_reply(env, 3).startswith("applied")
    ledger = ledger_of_run(env, run)
    assert [ledger[coverage_id]["status"] for coverage_id in UNIT_IDS[:2]] == ["covered"] * 2


def test_the_main_agent_reads_a_kept_reply_and_attaches_it_to_another_sub_agent(
    env: Env,
) -> None:
    env.script.sub = hunter_sub
    env.script.main = [
        seeded_three,
        hunting("hunter-1", "0,1", None),
        lambda messages: calls(("read_file", {"path": "/replies/hunter-1.json", "end_line": 3})),
        lambda messages: calls(
            spawn(
                "HUNT hunter-2 2",
                agent_id="hunter-2",
                attachments=[{"path": "/replies/hunter-1.json", "start_line": 1, "end_line": 3}],
            )
        ),
        stops_open,
    ]

    env.start(bookkeeping="muninn")

    pretty = json.dumps(json.loads(hunter_text("hunter-1", "0,1")), indent=2).splitlines()
    read = tool_reply(env, 3)
    assert read.splitlines()[0] == f"/replies/hunter-1.json ({len(pretty)} lines)"
    assert read.splitlines()[1].endswith(pretty[0])
    assert read.splitlines()[2].endswith(pretty[1])
    assert len(read.splitlines()) == 4
    prompt = env.requests("research")[1].messages[1].text
    assert '<attached path="/replies/hunter-1.json" lines="1-3">' in prompt
    assert "\n".join(pretty[:3]) in prompt


def test_a_sub_agent_cannot_read_the_replies(env: Env) -> None:
    def sub(messages: Sequence[BaseMessage]) -> AIMessage:
        if tool_outputs(messages):
            return text(tool_outputs(messages)[-1].text)
        if messages[1].text.startswith("HUNT"):
            return hunter_sub(messages)
        return calls(("read_file", {"path": "/replies/hunter-1.json"}))

    env.script.sub = sub
    env.script.main = [
        seeded_three,
        hunting("hunter-1", "0", None),
        lambda messages: calls(spawn("READ the reply", agent_id="reader-1")),
        stops_open,
    ]

    env.start(bookkeeping="muninn")

    answer = tool_reply(env, 3)
    assert answer.startswith("error:")
    assert "/replies" in answer


def test_the_notice_and_the_main_agents_read_tools_name_the_replies(env: Env) -> None:
    env.script.main = [lambda messages: calls(("ledger_overview", {}))]

    env.start(bookkeeping="muninn")

    [system] = [m for m in env.requests("main")[0].messages if isinstance(m, SystemMessage)]
    assert "/replies" in system.text
    assert "apply_reply" in system.text
    assert "units" in system.text


def specs_of(monkeypatch: pytest.MonkeyPatch) -> list[AgentSpec]:
    opened: list[AgentSpec] = []
    original = LangChainAgentEngine.open

    def capture(self: LangChainAgentEngine, spec: AgentSpec, meter: Any) -> Any:
        opened.append(spec)
        return original(self, spec, meter)

    monkeypatch.setattr(LangChainAgentEngine, "open", capture)
    return opened


SPAWN_DESCRIPTION_OF_AGENT_BOOKKEEPING = (
    "Start a sub-agent and wait for its reply. It starts with no other context than its prompt "
    "and attachments, and can only read the three folders."
)


@pytest.mark.parametrize("bookkeeping", [None, "agent"])
def test_with_agent_bookkeeping_spawn_has_no_units_and_nothing_is_kept(
    env: Env, monkeypatch: pytest.MonkeyPatch, bookkeeping: str | None
) -> None:
    opened = specs_of(monkeypatch)
    env.script.sub = hunter_sub
    env.script.main = [
        lambda messages: calls(spawn("HUNT hunter-1 0", agent_id="hunter-1")),
        lambda messages: calls(("read_file", {"path": "/replies/hunter-1.json"})),
        stops_open,
    ]

    run = env.start(bookkeeping=bookkeeping)

    [main] = [spec for spec in opened if spec.name == "main"]
    [spawn_tool] = [tool for tool in main.tools if tool.name == "spawn_subagent"]
    assert sorted(spawn_tool.args) == ["agent_id", "attachments", "prompt", "role"]
    assert spawn_tool.description == SPAWN_DESCRIPTION_OF_AGENT_BOOKKEEPING
    assert [tool.name for tool in main.tools] == list(MAIN_TOOLS)
    assert "/replies" not in "".join(tool.description for tool in main.tools)
    assert tool_reply(env, 2).startswith("error:")
    assert not env.store.node_bookkeeping(run.id, "audit").exists()
    [system] = [m for m in env.requests("main")[0].messages if isinstance(m, SystemMessage)]
    assert system.text == MAIN_INSTRUCTIONS.format(skill=SKILL, limit=4)


def test_with_muninn_bookkeeping_spawn_takes_units(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = specs_of(monkeypatch)
    env.script.main = [stops_open]

    env.start(bookkeeping="muninn")

    [main] = [spec for spec in opened if spec.name == "main"]
    [spawn_tool] = [tool for tool in main.tools if tool.name == "spawn_subagent"]
    assert sorted(spawn_tool.args) == ["agent_id", "attachments", "prompt", "role", "units"]
    assert "units" in spawn_tool.description


def test_a_rerun_from_a_later_node_keeps_the_replies_of_the_audit_node(env: Env) -> None:
    env.script.sub = hunter_sub
    env.script.main = [seeded_three, hunting("hunter-1", "0", ["u1"]), stops_open]
    env.model.answer = lambda messages: {"findings": []}
    flow = env.flow(4, None, REPORT_NODE, bookkeeping="muninn")
    run = env.engine().start(env.project, flow)
    assert run.status is RunStatus.SUCCEEDED, run.stop_reason

    again = env.engine().rerun(run.id, flow, "report")

    assert again.status is RunStatus.SUCCEEDED, again.stop_reason
    before = env.store.node_bookkeeping(run.id, "audit")
    after = env.store.node_bookkeeping(again.id, "audit")
    assert (after / "replies" / "hunter-1.json").read_text(encoding="utf-8") == (
        before / "replies" / "hunter-1.json"
    ).read_text(encoding="utf-8")
    assert (after / "candidates.json").exists() == (before / "candidates.json").exists()


def test_a_second_start_of_the_node_forgets_the_replies(env: Env) -> None:
    env.script.sub = hunter_sub
    env.script.main = [
        seeded_three,
        hunting("hunter-1", "0", ["u1"]),
        lambda messages: calls(("ledger_overview", {})),
    ]
    run = env.start(bookkeeping="muninn")
    kept = env.store.node_bookkeeping(run.id, "audit") / "replies" / "hunter-1.json"
    assert kept.exists()
    env.script.main_calls = 0
    env.script.main = [
        lambda messages: calls(("write_file", {"path": "/output/REPORT.md", "content": "x"}))
    ]

    env.engine().resume(run.id)

    assert not kept.exists()


def test_the_work_message_of_the_gate_names_verify_candidates_when_muninn_keeps_the_ledger(
    env: Env,
) -> None:
    env.script.sub = hunter_with_candidates
    env.script.main = [
        seeded_three,
        hunting("hunter-1", "0,1,2", ["u1", "u2", "u3"]),
        lambda messages: calls(
            (
                "write_file",
                {"path": "/output/run-metadata.json", "content": '{"run_status": "complete"}'},
            )
        ),
    ]

    run = env.start(bookkeeping="muninn", critic_rounds=1)

    [first, *_] = [message for message in muninn_messages(env, run) if "still open" in message]
    assert "Fingerprints with no record" in first
    assert "verify_candidates" in first
    assert "fresh verifier sub-agent, then write its final record" not in first


def hunter_with_candidates(messages: Sequence[BaseMessage]) -> AIMessage:
    entries = [
        hunter_entry(UNIT_IDS[index], "candidate", (fingerprint,))
        for index, fingerprint in enumerate(FINGERPRINTS)
    ]
    return text(json.dumps(hunter_reply(entries)))
