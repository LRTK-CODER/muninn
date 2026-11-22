from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from langgraph.checkpoint.base import BaseCheckpointSaver

from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import ScriptedChatModel, provider_for
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.core.errors import BudgetReachedError
from muninn.core.flow import load_flow
from muninn.core.models import NodeStatus, Project, Run, RunStatus
from muninn.core.pricing import Price, Rates
from muninn.flow.allowance import Allowance
from muninn.flow.runner import Engine

# At these rates the demo flow's replies cost: a tool call $0.12, a text reply $0.11 and a
# structured answer $0.013. The `list` node is 4 calls ($0.363), `auth` 3 ($0.243), `report` 2.
PRICES = {"scripted": Price(Rates(input=0.001, cached_input=0.001, output=0.002))}

GOOD = {
    "method": "GET",
    "path": "/users/v1",
    "access": "authenticated",
    "reason": "token_required guards the route",
    "found_by": "agent",
}


@dataclass
class Env:
    store: LocalRunStore
    project: Project
    model: ScriptedChatModel
    saver: BaseCheckpointSaver[Any]
    flow_path: Path

    def engine(self, budget: float | None = None) -> Engine:
        return Engine(
            self.store,
            provider_for(self.model),
            self.saver,
            SCHEMAS,
            prices=PRICES,
            budget=budget,
        )

    def start(self, budget: float | None = None) -> Run:
        return self.engine(budget).start(self.project, load_flow(self.flow_path, SCHEMAS))

    def statuses(self, run: Run) -> dict[str, NodeStatus]:
        return {n.node_id: n.status for n in self.store.list_node_runs(run.id)}

    def calls(self, prompt: str) -> int:
        return self.model.calls.count(prompt)


@pytest.fixture
def env(muninn_home: Path, tmp_path: Path) -> Iterator[Env]:
    store = LocalRunStore(muninn_home)
    with open_checkpointer(muninn_home) as saver:
        yield Env(
            store=store,
            project=create_project(store, tmp_path),
            model=demo_model(),
            saver=saver,
            flow_path=write_flow(tmp_path / "flow"),
        )


def test_a_run_stops_before_the_model_call_that_would_follow_the_budget(env: Env) -> None:
    run = env.start(budget=0.30)

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason == "budget of $0.30 reached ($0.35 spent)"
    assert env.calls("LIST") == 3
    assert env.calls("AUTH") == env.calls("REPORT") == 0
    assert env.statuses(run) == {
        "list": NodeStatus.FAILED,
        "auth": NodeStatus.PENDING,
        "report": NodeStatus.PENDING,
    }
    [list_node] = [n for n in env.store.list_node_runs(run.id) if n.node_id == "list"]
    assert list_node.error == run.stop_reason
    assert env.store.read_node_result(run.id, "list") is None


def test_a_node_that_needs_no_call_after_crossing_the_budget_succeeds(env: Env) -> None:
    run = env.start(budget=0.36)

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason == "budget of $0.36 reached ($0.363 spent)"
    assert env.statuses(run)["list"] is NodeStatus.SUCCEEDED
    assert env.store.read_node_result(run.id, "list") is not None
    assert env.calls("LIST") == 4
    assert env.calls("AUTH") == 0


def test_a_run_with_no_budget_is_not_capped(env: Env) -> None:
    run = env.start()

    assert run.status is RunStatus.SUCCEEDED
    assert env.calls("REPORT") == 2


def bad_then_good(env: Env) -> None:
    answers = [
        {"endpoints": [{**GOOD, "evidence": [{"file": "api_views/users.py", "line": 90}]}]},
        {"endpoints": [{**GOOD, "evidence": [{"file": "api_views/users.py", "line": 1}]}]},
    ]
    other = env.model.answer
    seen: list[int] = []

    def answer(messages: Sequence[BaseMessage]) -> dict[str, Any]:
        if messages[0].text != "AUTH":
            return other(messages)
        seen.append(len(messages))
        return answers[min(len(seen), len(answers)) - 1]

    env.model.answer = answer


def test_a_node_stopped_before_its_review_call_saves_nothing_and_resume_runs_it_again(
    env: Env,
) -> None:
    bad_then_good(env)

    run = env.start(budget=0.60)

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason is not None
    assert run.stop_reason.startswith("budget of $0.60 reached")
    assert env.calls("AUTH") == 3
    assert env.statuses(run)["auth"] is NodeStatus.FAILED
    assert env.store.read_node_result(run.id, "auth") is None
    assert env.store.read_node_issues(run.id, "auth") == []

    resumed = env.engine().resume(run.id)

    assert resumed.status is RunStatus.SUCCEEDED
    assert resumed.stop_reason is None
    assert env.calls("AUTH") == 3 + 3
    assert all(status is NodeStatus.SUCCEEDED for status in env.statuses(resumed).values())
    saved = env.store.read_node_result(run.id, "auth")
    assert saved is not None
    assert saved["endpoints"][0]["evidence"] == [{"file": "api_views/users.py", "line": 1}]


def test_a_resume_gets_a_fresh_allowance(env: Env) -> None:
    run = env.start(budget=0.36)
    assert run.status is RunStatus.STOPPED

    resumed = env.engine(0.40).resume(run.id)

    assert resumed.status is RunStatus.SUCCEEDED


def test_the_same_engine_does_not_carry_an_allowance_from_one_run_to_the_next(env: Env) -> None:
    engine = env.engine(0.40)
    flow = load_flow(env.flow_path, SCHEMAS)

    first = engine.start(env.project, flow)
    second = engine.start(env.project, flow)

    assert first.status is second.status is RunStatus.STOPPED
    assert env.calls("LIST") == 8


def without_usage(env: Env) -> None:
    before = env.model.respond

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        reply = before(messages)
        return AIMessage(content=reply.content, tool_calls=reply.tool_calls)

    env.model.respond = respond


def test_a_reply_without_usage_stops_a_run_that_has_a_budget(env: Env) -> None:
    without_usage(env)

    run = env.start(budget=100.0)

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason is not None
    assert "cost" in run.stop_reason
    assert "unknown" in run.stop_reason
    assert "100" in run.stop_reason
    assert env.calls("LIST") == 1
    assert env.statuses(run)["list"] is NodeStatus.FAILED


def test_a_reply_without_usage_does_not_stop_a_run_with_no_budget(env: Env) -> None:
    without_usage(env)

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED
    assert env.calls("LIST") == 4


def test_ten_replies_of_ten_cents_reach_a_budget_of_one_dollar() -> None:
    allowance = Allowance(1.00)
    for _ in range(10):
        allowance.add(0.10)

    with pytest.raises(BudgetReachedError):
        allowance.check()


def test_the_reason_keeps_a_budget_under_a_hundredth_of_a_cent_readable() -> None:
    allowance = Allowance(0.00001)
    allowance.add(0.00012)

    with pytest.raises(BudgetReachedError) as stopped:
        allowance.check()

    assert "budget of $0.00001 reached ($0.00012 spent)" in str(stopped.value)
