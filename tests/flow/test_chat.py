from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from benchmarks.scoring.runs import human_nodes
from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import FakeToolRunner, ScriptedChatModel, provider_for, text, tool_call
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.core.errors import RunInProgressError, RunNotFoundError, RunNotResumableError
from muninn.core.flow import Flow, load_flow
from muninn.core.models import NodeRun, NodeStatus, Project, Run, RunStatus
from muninn.core.pricing import TokenUsage
from muninn.core.skills import skill_digest, skill_path
from muninn.flow.ports import NodeFinished, NodeStarted, RunEvent, StructuredOutput
from muninn.flow.runner import Engine
from sample_prices import sample_price, sample_prices

QUESTION = "Why is /users/v1 marked authenticated?"
ANSWER = "Because token_required guards it."
NOTICE_SAVED = "muninn saved your last structured answer"

AUTH_NODE = {
    "id": "auth",
    "kind": "agent",
    "prompt": "AUTH",
    "tools": ["grep"],
    "output": "endpoint-auth",
}
LIST_NODE = {
    "id": "list",
    "kind": "agent",
    "prompt": "LIST",
    "tools": ["list_files", "read_file"],
    "output": "files",
}
TOOL_NODE = {
    "id": "noir",
    "kind": "tool",
    "tool": {"name": "noir", "image": f"noir:1@sha256:{'a' * 64}", "run": ["noir", "{source}"]},
}


def flow_of(*nodes: dict[str, Any]) -> Flow:
    return Flow.model_validate({"name": "demo", "model": "codex:scripted", "nodes": list(nodes)})


@dataclass
class Env:
    store: LocalRunStore
    project: Project
    model: ScriptedChatModel
    engine: Engine
    runner: FakeToolRunner
    events: list[RunEvent]
    flow_path: Path
    home: Path = field(default_factory=Path)

    def start(self, flow: Flow | None = None) -> Run:
        run = self.engine.start(self.project, flow or load_flow(self.flow_path, SCHEMAS))
        assert run.status is RunStatus.SUCCEEDED, run.stop_reason
        return run

    def with_budget(self, budget: float) -> Engine:
        return replace(self.engine, budget=budget)

    def row(self, run_id: str, node_id: str) -> NodeRun:
        return next(r for r in self.store.list_node_runs(run_id) if r.node_id == node_id)

    def node_file(self, run_id: str, node_id: str, name: str) -> Path:
        return self.home / "projects" / "demo" / "runs" / run_id / "nodes" / node_id / name

    def answers_with(self, *replies: AIMessage) -> list[list[BaseMessage]]:
        """Answer the model calls from now on with these replies, in turn. Returns what the model
        was sent at each call."""
        sent: list[list[BaseMessage]] = []
        queue = list(replies)

        def respond(messages: Sequence[BaseMessage]) -> AIMessage:
            sent.append(list(messages))
            return queue.pop(0)

        self.model.respond = respond
        return sent


@pytest.fixture(params=list(StructuredOutput))
def env(request: pytest.FixtureRequest, muninn_home: Path, tmp_path: Path) -> Iterator[Env]:
    store = LocalRunStore(muninn_home)
    model = demo_model()
    model.structured_output = request.param
    runner = FakeToolRunner()
    events: list[RunEvent] = []
    with open_checkpointer(muninn_home) as saver:
        yield Env(
            store=store,
            project=create_project(store, tmp_path),
            model=model,
            engine=Engine(
                store,
                provider_for(model),
                saver,
                SCHEMAS,
                observer=events.append,
                tool_runner=runner,
                prices=sample_prices(),
            ),
            runner=runner,
            events=events,
            flow_path=write_flow(tmp_path / "flow"),
            home=muninn_home,
        )


def record_of(env: Env, run_id: str) -> dict[str, Any]:
    nodes = env.store.list_node_runs(run_id)
    return {
        "run": env.store.get_run(run_id),
        "rows": nodes,
        "results": {n.node_id: env.store.read_node_result(run_id, n.node_id) for n in nodes},
        "issues": {n.node_id: env.store.read_node_issues(run_id, n.node_id) for n in nodes},
        "messages": {n.node_id: env.store.read_messages(run_id, n.node_id) for n in nodes},
    }


def files_of(env: Env, run_id: str) -> dict[str, bytes]:
    root = env.home / "projects" / "demo" / "runs" / run_id
    return {
        str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()
    }


def asking(env: Env, run: Run, node_id: str = "auth") -> Run:
    env.answers_with(text(ANSWER))
    answered = env.engine.chat(run.id, node_id, QUESTION)
    assert answered.run.status is RunStatus.SUCCEEDED, answered.run.stop_reason
    return answered.run


def test_a_question_makes_a_new_run_that_copies_every_node_and_adds_the_exchange(env: Env) -> None:
    old = env.start()
    env.answers_with(text(ANSWER))

    answered = env.engine.chat(old.id, "auth", QUESTION)

    new = answered.run
    assert answered.text == ANSWER
    assert new.status is RunStatus.SUCCEEDED
    assert new.id != old.id
    assert new.note == f"chat with auth of {old.id}"
    assert (new.project, new.flow_name, new.flow_sha256, new.source_snapshot) == (
        old.project,
        old.flow_name,
        old.flow_sha256,
        old.source_snapshot,
    )
    assert env.store.read_flow(new.id) == env.store.read_flow(old.id)
    before, after = record_of(env, old.id), record_of(env, new.id)
    assert after["results"] == before["results"]
    assert after["issues"] == before["issues"]
    for node_id in ("list", "report"):
        assert after["messages"][node_id] == before["messages"][node_id]
    old_lines, new_lines = before["messages"]["auth"], after["messages"]["auth"]
    assert new_lines[: len(old_lines)] == old_lines
    notice, asked, replied = new_lines[len(old_lines) :]
    assert [notice["role"], asked["role"], replied["role"]] == ["muninn", "user", "assistant"]
    assert NOTICE_SAVED in notice["content"]
    assert (asked["content"], replied["content"]) == (QUESTION, ANSWER)
    assert [row.status for row in env.store.list_node_runs(new.id)] == [NodeStatus.SUCCEEDED] * 3


def test_the_model_is_sent_the_old_conversation_then_the_notice_then_the_question(
    env: Env,
) -> None:
    old = env.start()
    stored = env.store.read_messages(old.id, "auth")
    sent = env.answers_with(text(ANSWER))

    env.engine.chat(old.id, "auth", QUESTION)

    [messages] = sent
    assert [type(m) for m in messages[:2]] == [SystemMessage, HumanMessage]
    assert messages[0].text == "AUTH"
    assert [m.text for m in messages[: len(stored)]] == [m["content"] for m in stored]
    notice, asked = messages[-2:]
    assert NOTICE_SAVED in notice.text
    if env.model.structured_output is StructuredOutput.STRICT_TOOL:
        assert isinstance(notice, ToolMessage)
        assert notice.tool_call_id == "final"
    else:
        assert type(notice) is HumanMessage
    assert type(asked) is HumanMessage
    assert asked.text == QUESTION


def test_the_old_run_is_unchanged_down_to_its_files(env: Env) -> None:
    old = env.start()
    record, files = record_of(env, old.id), files_of(env, old.id)

    asking(env, old)

    assert record_of(env, old.id) == record
    assert files_of(env, old.id) == files


def test_only_the_chat_node_calls_a_model(env: Env) -> None:
    old = env.start()
    calls = len(env.model.calls)

    asking(env, old)

    assert env.model.calls[calls:] == ["AUTH"]


def test_a_tool_node_after_the_chat_node_is_neither_prepared_nor_run(env: Env) -> None:
    old = env.start(flow_of(LIST_NODE, AUTH_NODE, TOOL_NODE))
    prepared, runs = list(env.runner.prepared), list(env.runner.runs)

    new = asking(env, old)

    assert (env.runner.prepared, env.runner.runs) == (prepared, runs)
    assert env.store.read_node_result(new.id, "noir") == env.store.read_node_result(old.id, "noir")
    assert env.store.read_node_exec(new.id, "noir") == env.store.read_node_exec(old.id, "noir")
    assert env.store.read_node_stderr(new.id, "noir") == env.store.read_node_stderr(old.id, "noir")


def test_the_chat_node_row_adds_the_exchange_to_the_copied_counts(env: Env) -> None:
    old = env.start()
    before = env.row(old.id, "auth")
    assert before.cost_usd is not None

    new = asking(env, old)

    after = env.row(new.id, "auth")
    spent = sample_price("scripted").cost(TokenUsage(100, 0, 5))
    assert after.status is NodeStatus.SUCCEEDED
    assert after.input_tokens == before.input_tokens + 100
    assert after.output_tokens == before.output_tokens + 5
    assert after.tool_calls == before.tool_calls
    assert after.cost_usd == pytest.approx(before.cost_usd + spent)
    assert (after.model, after.billing) == (before.model, before.billing)
    for other in ("list", "report"):
        assert env.row(new.id, other).cost_usd == env.row(old.id, other).cost_usd


def test_a_cost_that_is_unknown_stays_unknown(env: Env) -> None:
    old = env.start()
    env.answers_with(AIMessage(content=ANSWER))

    new = env.engine.chat(old.id, "auth", QUESTION).run

    assert new.status is RunStatus.SUCCEEDED
    assert env.row(new.id, "auth").cost_usd is None
    assert env.row(new.id, "list").cost_usd is not None


def test_the_chat_node_shows_the_person_message_to_the_benchmark_and_the_old_run_does_not(
    env: Env,
) -> None:
    old = env.start()

    new = asking(env, old)

    assert human_nodes(env.store, new.id) == ["auth"]
    assert human_nodes(env.store, old.id) == []


def test_the_progress_shows_the_chat_node_only(env: Env) -> None:
    old = env.start()
    env.events.clear()

    asking(env, old)

    started = [e.node_id for e in env.events if isinstance(e, NodeStarted)]
    finished = [e for e in env.events if isinstance(e, NodeFinished)]
    assert started == ["auth"]
    assert [(e.node_id, e.status) for e in finished] == [("auth", NodeStatus.SUCCEEDED)]


def test_the_model_may_read_a_file_before_it_answers(env: Env) -> None:
    old = env.start()
    sent = env.answers_with(tool_call("grep", {"pattern": "def books"}, "q1"), text(ANSWER))

    answered = env.engine.chat(old.id, "auth", QUESTION)

    assert answered.text == ANSWER
    new = answered.run
    before = env.store.read_messages(old.id, "auth")
    after = env.store.read_messages(new.id, "auth")
    assert [m["role"] for m in after[len(before) :]] == [
        "muninn",
        "user",
        "assistant",
        "tool",
        "assistant",
    ]
    assert after[len(before) + 2]["tool_calls"][0]["name"] == "grep"
    assert "api_views/users.py" in after[len(before) + 3]["content"]
    assert env.row(new.id, "auth").tool_calls == env.row(old.id, "auth").tool_calls + 1
    assert isinstance(sent[1][-1], ToolMessage)


def test_a_second_question_continues_the_conversation_of_the_first(env: Env) -> None:
    first = asking(env, env.start())
    sent = env.answers_with(text("Yes."))

    second = env.engine.chat(first.id, "auth", "Is that the only guard?").run

    [messages] = sent
    texts = [str(m.text) for m in messages]
    assert QUESTION in texts
    assert ANSWER in texts
    assert texts[-1] == "Is that the only guard?"
    assert texts.index(QUESTION) < texts.index(ANSWER) < len(texts) - 1
    assert second.note == f"chat with auth of {first.id}"
    lines = env.store.read_messages(second.id, "auth")
    assert [m["content"] for m in lines if m["role"] == "user"] == [
        QUESTION,
        "Is that the only guard?",
    ]


def test_a_failed_exchange_ends_the_run_failed_with_nothing_to_resume(env: Env) -> None:
    old = env.start()
    env.model.failing = {"AUTH"}

    new = env.engine.chat(old.id, "auth", QUESTION).run

    assert new.status is RunStatus.FAILED
    assert new.stop_reason == "model unavailable for AUTH"
    assert env.row(new.id, "auth").status is NodeStatus.FAILED
    assert env.store.read_node_result(new.id, "auth") == env.store.read_node_result(old.id, "auth")
    users = [m for m in env.store.read_messages(new.id, "auth") if m["role"] == "user"]
    assert [m["content"] for m in users] == [QUESTION]
    with pytest.raises(RunNotResumableError, match="Ask again from run"):
        env.engine.resume(new.id)


def test_a_usage_limit_stops_the_run_with_nothing_to_resume(env: Env) -> None:
    old = env.start()
    env.model.limited = {"AUTH"}

    new = env.engine.chat(old.id, "auth", QUESTION).run

    assert new.status is RunStatus.STOPPED
    assert new.stop_reason == "usage limit reached for AUTH"
    with pytest.raises(RunNotResumableError, match="Ask again from run"):
        env.engine.resume(new.id)


def test_an_interrupt_stops_the_run(env: Env) -> None:
    old = env.start()

    def interrupted(messages: Sequence[BaseMessage]) -> AIMessage:
        raise KeyboardInterrupt

    env.model.respond = interrupted

    new = env.engine.chat(old.id, "auth", QUESTION).run

    assert new.status is RunStatus.STOPPED
    assert new.stop_reason == "interrupted"


@pytest.mark.parametrize(
    ("trouble", "status", "reason"),
    [
        (KeyboardInterrupt(), RunStatus.STOPPED, "interrupted"),
        (OSError("disk full"), RunStatus.FAILED, "disk full"),
    ],
)
def test_a_trouble_between_the_checkpoint_writes_ends_the_run_and_leaves_nothing_to_resume(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    trouble: BaseException,
    status: RunStatus,
    reason: str,
) -> None:
    old = env.start()
    before = (record_of(env, old.id), files_of(env, old.id))
    saver = type(env.engine.checkpointer)
    put = saver.put
    writes: list[str] = []

    def troubled_after_the_second_write(self: Any, *args: Any, **kwargs: Any) -> Any:
        written = put(self, *args, **kwargs)
        writes.append("put")
        if len(writes) == 2:
            raise trouble
        return written

    monkeypatch.setattr(saver, "put", troubled_after_the_second_write)
    new = env.engine.chat(old.id, "auth", QUESTION).run
    monkeypatch.setattr(saver, "put", put)
    calls = len(env.model.calls)

    assert new.status is status
    assert new.stop_reason == reason
    assert env.store.get_run(new.id).status is status
    assert (record_of(env, old.id), files_of(env, old.id)) == before
    with pytest.raises(RunNotResumableError, match="Ask again from run"):
        env.engine.resume(new.id)
    assert len(env.model.calls) == calls


def test_a_reached_budget_stops_the_run_before_the_next_call(env: Env) -> None:
    old = env.start()
    sent = env.answers_with(tool_call("grep", {"pattern": "def"}, "q1"), text(ANSWER))

    new = env.with_budget(0.00001).chat(old.id, "auth", QUESTION).run

    assert new.status is RunStatus.STOPPED
    assert new.stop_reason is not None
    assert new.stop_reason.startswith("budget of $0.00001 reached")
    assert len(sent) == 1
    with pytest.raises(RunNotResumableError, match="Ask again from run"):
        env.engine.resume(new.id)


def test_a_resume_refuses_to_restart_a_node_that_holds_a_person_message(env: Env) -> None:
    env.model.failing = {"AUTH"}
    failed = env.engine.start(env.project, load_flow(env.flow_path, SCHEMAS))
    assert failed.status is RunStatus.FAILED
    env.store.append_message(
        failed.id, "auth", {"role": "user", "content": QUESTION, "at": "2026-11-23T00:00:00+00:00"}
    )
    before = (record_of(env, failed.id), files_of(env, failed.id))
    env.model.failing = set()
    calls = len(env.model.calls)

    with pytest.raises(RunNotResumableError, match="person's message") as refused:
        env.engine.resume(failed.id)

    assert "auth" in str(refused.value)
    assert "chat" in str(refused.value)
    assert (record_of(env, failed.id), files_of(env, failed.id)) == before
    assert len(env.model.calls) == calls


@pytest.mark.parametrize("message", ["", "   \n\t"])
def test_an_empty_message_is_refused_and_writes_nothing(env: Env, message: str) -> None:
    old = env.start()

    with pytest.raises(RunNotResumableError, match="message"):
        env.engine.chat(old.id, "auth", message)

    assert [run.id for run in env.store.list_runs()] == [old.id]


def refusal(env: Env, run_id: str, node_id: str = "auth") -> RunNotResumableError:
    runs = [run.id for run in env.store.list_runs()]
    calls = len(env.model.calls)
    with pytest.raises(RunNotResumableError) as refused:
        env.engine.chat(run_id, node_id, QUESTION)
    assert [run.id for run in env.store.list_runs()] == runs
    assert len(env.model.calls) == calls
    return refused.value


def test_a_run_that_does_not_exist_is_refused(env: Env) -> None:
    with pytest.raises(RunNotFoundError):
        env.engine.chat("20260101-000000-abcd", "auth", QUESTION)

    assert env.store.list_runs() == []


def test_a_node_the_flow_does_not_have_is_refused_with_the_node_names(env: Env) -> None:
    old = env.start()

    assert "nope" in str(refusal(env, old.id, "nope"))
    assert "list, auth, report" in str(refusal(env, old.id, "nope"))


def test_a_tool_node_is_refused(env: Env) -> None:
    old = env.start(flow_of(LIST_NODE, TOOL_NODE, AUTH_NODE))

    assert "tool node" in str(refusal(env, old.id, "noir"))


def test_an_audit_node_is_refused(env: Env) -> None:
    old = env.start(flow_of(LIST_NODE, AUTH_NODE))
    audit = {
        "id": "audit",
        "kind": "audit",
        "model": "codex:scripted",
        "skill": {"name": "security-audit", "digest": skill_digest(skill_path("security-audit"))},
        "task": "Audit it.",
    }
    swapped = flow_of(LIST_NODE, AUTH_NODE, audit)
    env.store.write_flow(old.id, swapped.model_dump_json())

    assert "audit node" in str(refusal(env, old.id, "audit"))


def test_a_run_that_is_held_by_a_process_is_refused(env: Env) -> None:
    old = env.start()

    with env.store.hold_run(old), pytest.raises(RunInProgressError):
        env.engine.chat(old.id, "auth", QUESTION)

    assert [run.id for run in env.store.list_runs()] == [old.id]


@pytest.mark.parametrize("status", [RunStatus.RUNNING, RunStatus.STOPPED, RunStatus.FAILED])
def test_a_run_that_did_not_succeed_is_refused(env: Env, status: RunStatus) -> None:
    old = env.start()
    env.store.save_run(replace(old, status=status))

    assert status in str(refusal(env, old.id))


def test_a_node_that_did_not_succeed_is_refused(env: Env) -> None:
    old = env.start()
    env.store.save_node_run(replace(env.row(old.id, "auth"), status=NodeStatus.FAILED))

    assert "did not succeed" in str(refusal(env, old.id))


def test_a_node_with_no_saved_result_is_refused(env: Env) -> None:
    old = env.start()
    env.node_file(old.id, "auth", "result.json").unlink()

    assert "no saved result" in str(refusal(env, old.id))


def test_a_node_that_ran_more_than_one_pass_is_refused(env: Env) -> None:
    findings = {
        "id": "vulnerabilities",
        "kind": "agent",
        "prompt": "VULNERABILITIES",
        "output": "findings",
        "repeat": 2,
    }
    env.model.answer = lambda messages: {"findings": []}
    old = env.start(flow_of(findings))

    assert "pass" in str(refusal(env, old.id, "vulnerabilities"))


def test_a_node_that_gives_its_result_in_parts_is_refused(env: Env) -> None:
    controls = {
        "id": "controls",
        "kind": "agent",
        "prompt": "CONTROLS",
        "output": "endpoint-controls",
    }
    old = env.start(flow_of(controls))

    assert "parts" in str(refusal(env, old.id, "controls"))
