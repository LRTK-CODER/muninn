from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from langgraph.checkpoint.base import BaseCheckpointSaver

from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import FakeProvider, ScriptedChatModel, chat_for
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.adapters.spend_book import LocalSpendBook
from muninn.core.flow import load_flow
from muninn.core.models import Billing, NodeStatus, Project, Run, RunStatus
from muninn.core.pricing import Price, Rates
from muninn.core.spend import ProviderSpend
from muninn.flow.runner import Engine

# At these rates the demo flow's replies cost: a tool call $0.12, a text reply $0.11 and a
# structured answer $0.013. The `list` node is 4 calls ($0.363), `auth` 3 ($0.243), `report` 2
# ($0.123), the whole flow $0.729.
PRICES = {"scripted": Price(Rates(input=0.001, cached_input=0.001, output=0.002))}


@dataclass
class Env:
    home: Path
    store: LocalRunStore
    project: Project
    model: ScriptedChatModel
    saver: BaseCheckpointSaver[Any]
    flow_dir: Path

    def engine(self, billing: Billing = Billing.API, budget: float | None = None) -> Engine:
        return Engine(
            self.store,
            FakeProvider(chat_for(self.model, billing), providers=frozenset({"openai"})),
            self.saver,
            SCHEMAS,
            prices=PRICES,
            budget=budget,
            spend_book=LocalSpendBook(self.home),
        )

    def start(self, billing: Billing = Billing.API, budget: float | None = None) -> Run:
        flow = load_flow(self.flow_dir / "flow.yaml", SCHEMAS)
        return self.engine(billing, budget).start(self.project, flow)

    def statuses(self, run: Run) -> dict[str, NodeStatus]:
        return {n.node_id: n.status for n in self.store.list_node_runs(run.id)}

    @property
    def book(self) -> LocalSpendBook:
        return LocalSpendBook(self.home)


@pytest.fixture
def env(muninn_home: Path, tmp_path: Path) -> Iterator[Env]:
    store = LocalRunStore(muninn_home)
    with open_checkpointer(muninn_home) as saver:
        flow_dir = tmp_path / "flow"
        write_flow(flow_dir, "openai:scripted")
        yield Env(
            home=muninn_home,
            store=store,
            project=create_project(store, tmp_path),
            model=demo_model(),
            saver=saver,
            flow_dir=flow_dir,
        )


def test_each_reply_billed_to_an_api_writes_one_line_for_its_run(env: Env) -> None:
    run = env.start()

    assert run.status is RunStatus.SUCCEEDED
    assert pytest.approx(env.book.run_spent(run.id)) == 0.729
    [spent] = env.book.providers().values()
    assert pytest.approx(spent.spent_usd) == 0.729
    assert spent.unknown_replies == 0


def test_a_run_stops_before_the_call_after_the_cap_is_reached(env: Env) -> None:
    env.book.set_cap("openai", 0.13)

    run = env.start()

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason == "spending cap of $0.13 for openai reached ($0.24 spent)"
    assert env.model.calls == ["LIST", "LIST"]
    assert env.statuses(run)["list"] is NodeStatus.FAILED


def test_a_second_command_is_refused_its_first_call_by_what_the_first_one_spent(
    env: Env,
) -> None:
    first = env.start()
    assert first.status is RunStatus.SUCCEEDED
    calls = len(env.model.calls)
    env.book.set_cap("openai", 0.7)

    second = env.start()

    assert second.status is RunStatus.STOPPED
    assert second.stop_reason == "spending cap of $0.70 for openai reached ($0.729 spent)"
    assert len(env.model.calls) == calls


def test_a_reply_billed_to_a_subscription_writes_nothing_and_meets_no_cap(env: Env) -> None:
    env.book.set_cap("openai", 0.01)

    subscription = env.start(Billing.SUBSCRIPTION)

    assert subscription.status is RunStatus.SUCCEEDED
    assert env.book.providers() == {"openai": ProviderSpend(0.01, 0.0, 0)}

    api = env.start(Billing.API)

    assert api.status is RunStatus.STOPPED, "the same cap stops a run billed to the API"


def without_usage(model: ScriptedChatModel) -> None:
    before = model.respond

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        reply = before(messages)
        return AIMessage(content=reply.content, tool_calls=reply.tool_calls)

    model.respond = respond


def test_a_reply_of_unknown_cost_writes_a_line_with_no_amount_and_the_cap_lets_the_run_go_on(
    env: Env,
) -> None:
    without_usage(env.model)
    env.book.set_cap("openai", 100.0)

    run = env.start()

    assert run.status is RunStatus.SUCCEEDED
    spent = env.book.providers()["openai"]
    assert spent.unknown_replies == 6, "one line for each reply without usage data"
    assert pytest.approx(spent.spent_usd) == 3 * 0.013


def test_a_reply_of_unknown_cost_still_stops_a_run_with_a_budget_under_a_cap(env: Env) -> None:
    without_usage(env.model)
    env.book.set_cap("openai", 100.0)

    run = env.start(budget=100.0)

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason is not None
    assert run.stop_reason.startswith("budget of $100.00 is set but the cost")
    assert env.book.providers()["openai"].unknown_replies == 1


def test_the_budget_and_the_cap_both_hold_and_the_lower_one_stops_first(env: Env) -> None:
    env.book.set_cap("openai", 0.5)

    by_budget = env.start(budget=0.3)
    by_cap = env.start(budget=5.0)

    assert by_budget.stop_reason == "budget of $0.30 reached ($0.35 spent)"
    assert by_cap.stop_reason == "spending cap of $0.50 for openai reached ($0.59 spent)"


def test_with_no_cap_nothing_stops_and_the_book_still_gets_its_lines(env: Env) -> None:
    for _ in range(3):
        assert env.start().status is RunStatus.SUCCEEDED

    assert pytest.approx(env.book.spent("openai")) == 3 * 0.729
