import itertools
import json
import shutil
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.base import BaseCheckpointSaver

from audit_fixtures import valid_ledger, valid_records
from fakes import Request, ScriptedChatModel, provider_for, text
from folder_cases import (
    SECOND_TURN,
    SUBAGENT_CASES,
    first_turn,
    judged,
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
from muninn.core.errors import (
    FlowLoadError,
    ModelCallError,
    RunNotResumableError,
    UsageLimitError,
)
from muninn.core.flow import Flow
from muninn.core.models import NodeRun, NodeStatus, Project, Run, RunStatus
from muninn.core.pricing import Price, Rates
from muninn.core.results import AuditOutput
from muninn.core.skills import skill_digest, skill_path
from muninn.flow.audit import MAIN_INSTRUCTIONS, ROLE_WORK, SUBAGENT_INSTRUCTIONS
from muninn.flow.runner import Engine

TASK = "Run a full audit of /target with the standard profile."
SKILL = "/skills/security-audit"
PRICES = {"scripted": Price(Rates(input=0.001, cached_input=0.001, output=0.002))}
FINGERPRINTS = ("src-handler-missing-check", "src-parser-size-hypothesis", "src-router-auth-bypass")
READ_TOOLS = ("list_files", "read_file", "grep")
MAIN_TOOLS = (*READ_TOOLS, "write_file", "edit_file", "spawn_subagent")
KEPT = 2
REPORT_PROMPT = "REPORT"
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


@dataclass
class Script:
    """The scripted replies: one turn for each main agent call, one function for sub-agents."""

    main: list[Turn] = field(default_factory=list)
    sub: Turn = sub_answer
    main_calls: int = 0

    def respond(self, messages: Sequence[BaseMessage]) -> AIMessage:
        match kind_of(messages):
            case "summary":
                return text("SUMMARY of the audit so far")
            case "report":
                return text("noted")
            case "main":
                turn = self.main[self.main_calls] if self.main_calls < len(self.main) else None
                self.main_calls += 1
                return text("done") if turn is None else turn(messages)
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

    def engine(
        self, budget: float | None = None, summary_trigger_tokens: int | None = None
    ) -> Engine:
        agent_engine = (
            LangChainAgentEngine()
            if summary_trigger_tokens is None
            else LangChainAgentEngine(summary_trigger_tokens, summary_kept_messages=KEPT)
        )
        return Engine(
            self.store,
            provider_for(self.model),
            self.saver,
            prices=PRICES,
            budget=budget,
            agent_engine=agent_engine,
            skill_scripts=NodeSkillScripts,
        )

    def flow(
        self, max_subagents: int = 4, digest: str | None = None, *after: dict[str, Any]
    ) -> Flow:
        node = {
            "id": "audit",
            "kind": "audit",
            "model": "codex:scripted",
            "skill": {"name": "security-audit", "digest": digest or skill_digest(self.skill)},
            "task": TASK,
            "max_subagents": max_subagents,
        }
        return Flow.model_validate(
            {"name": "audit", "model": "codex:scripted", "nodes": [node, *after]}
        )

    def start(self, max_subagents: int = 4, **engine: Any) -> Run:
        return self.engine(**engine).start(self.project, self.flow(max_subagents))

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
    model = ScriptedChatModel(respond=script.respond, answer=unused)
    with open_checkpointer(muninn_home) as saver:
        yield Env(store, project, saver, bundled / "security-audit", outside, source, script, model)


def unused(messages: Sequence[BaseMessage]) -> dict[str, Any]:
    raise AssertionError("an audit node asks for no structured answer")


def valid_output_writes() -> AIMessage:
    scripts = NodeSkillScripts(skill_path("security-audit"))
    return calls(
        (
            "write_file",
            {
                "path": "/output/coverage-ledger.json",
                "content": valid_ledger(scripts, FINGERPRINTS),
            },
        ),
        ("write_file", {"path": "/output/findings.json", "content": json.dumps(valid_records())}),
        (
            "write_file",
            {"path": "/output/run-metadata.json", "content": '{"run_status": "complete"}'},
        ),
    )


def three_spawns(messages: Sequence[BaseMessage]) -> AIMessage:
    return calls(
        spawn("UNIT-1 check the router"),
        spawn("UNIT-2 check the store", role="general"),
        spawn("UNIT-3 check the parser"),
    )


def test_an_audit_run_succeeds_with_the_counts_of_its_output(env: Env) -> None:
    env.script.main = [three_spawns, lambda messages: valid_output_writes()]

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    result = AuditOutput.from_json(saved)
    assert result.schema_id() == "audit-output/1"
    assert (result.run_status, result.incomplete_reason, result.subagents) == ("complete", None, 3)
    assert result.records == {"confirmed": 1, "needs_validation": 1, "rejected": 1}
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


def test_the_main_conversation_is_recorded_each_message_once_in_order(env: Env) -> None:
    env.script.main = [three_spawns, lambda messages: valid_output_writes()]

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
        TASK,
        "done",
    ]
    assert [len(line.get("tool_calls", [])) for line in lines if line["role"] == "assistant"] == [
        3,
        3,
        0,
    ]
    assert lines[3]["content"] == "answer to UNIT-1 check the router"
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


def test_the_summary_replaces_older_messages_in_later_main_calls(env: Env) -> None:
    env.script.main = [
        lambda messages: calls(("read_file", {"path": "/target/app.py"})),
        lambda messages: calls(("read_file", {"path": "/target/db.py"})),
        lambda messages: calls(("read_file", {"path": "/target/README.md"})),
    ]

    run = env.start(summary_trigger_tokens=1)

    last = env.requests("main")[-1].messages
    assert any("SUMMARY of the audit so far" in message.text for message in last)
    assert TASK not in [message.text for message in last]
    assert len(last) <= 2 + KEPT
    lines = env.store.read_messages(run.id, "audit")
    assert [line["content"] for line in lines].count(TASK) == 1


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
        )
    ]

    run = env.start()

    assert env.requests("research", "general") == []
    replies = [output.text for output in tool_outputs(env.requests("main")[1].messages)]
    assert all(reply.startswith("error: no sub-agent started") for reply in replies)
    assert "OUTSIDE-SECRET" not in "".join(replies)
    assert run.status is RunStatus.FAILED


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
    env.script.main = [three_spawns, lambda messages: valid_output_writes()]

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
            spawn("UNIT-2"),
        ),
        lambda messages: valid_output_writes(),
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
