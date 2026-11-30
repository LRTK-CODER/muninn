from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_failed_call_cost import write_flow_of_the_first_node

from demo import SCHEMAS, create_project
from fake_api import FakeApi, anthropic_declined_reply, anthropic_text_reply, fake_api
from muninn.adapters.api import ApiProvider
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.providers import ProviderTable
from muninn.adapters.run_store import LocalRunStore
from muninn.adapters.spend_book import LocalSpendBook
from muninn.core.flow import load_flow
from muninn.core.models import NodeStatus, Run, RunStatus
from muninn.core.pricing import Price, Rates
from muninn.core.results import RESULT_SCHEMAS
from muninn.flow.runner import Engine

PRICES = {"model-fake": Price(Rates(input=0.001, cached_input=0.001, output=0.002))}
EXPLANATION = "The request was declined by a safety classifier."


@pytest.fixture(autouse=True)
def _demo_schemas(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, schema in SCHEMAS.items():
        monkeypatch.setitem(RESULT_SCHEMAS, name, schema)


class Started:
    def __init__(self, run: Run, store: LocalRunStore, server: FakeApi) -> None:
        self.run = run
        self.store = store
        self.requests = len(server.requests)

    def node_error(self) -> str | None:
        [node] = self.store.list_node_runs(self.run.id)
        assert node.status is NodeStatus.FAILED
        return node.error

    def record(self) -> list[dict[str, Any]]:
        return self.store.read_messages(self.run.id, "list")


@pytest.fixture
def started(muninn_home: Path, tmp_path: Path) -> Callable[..., Started]:
    def start(*replies: Any) -> Started:
        store = LocalRunStore(muninn_home)
        project = create_project(store, tmp_path)
        flow = write_flow_of_the_first_node(tmp_path / "flow", "anthropic:model-fake")
        with fake_api() as server, open_checkpointer(muninn_home) as saver:
            server.replies.extend(replies)
            api = ApiProvider(
                "anthropic",
                home=muninn_home,
                environ={"ANTHROPIC_API_KEY": "not-a-real-key"},
                base_url=server.url,
            )
            engine = Engine(
                store,
                ProviderTable({"anthropic": api}),
                saver,
                SCHEMAS,
                prices=PRICES,
                spend_book=LocalSpendBook(muninn_home),
            )
            run = engine.start(project, load_flow(flow, SCHEMAS))
            return Started(run, store, server)

    return start


def test_a_declined_first_reply_fails_the_node_after_one_request_and_names_the_decline(
    started: Callable[..., Started],
) -> None:
    result = started(anthropic_declined_reply())

    assert result.run.status is RunStatus.FAILED
    assert result.requests == 1
    error = result.node_error()
    assert error is not None
    assert error.startswith(f"the model declined the request (category cyber): {EXPLANATION}")


def test_the_record_of_a_declined_node_ends_with_the_declined_reply_and_its_usage(
    started: Callable[..., Started],
) -> None:
    result = started(anthropic_declined_reply())

    last = result.record()[-1]
    assert last["role"] == "assistant"
    assert last["content"] == ""
    assert last["declined"] == {
        "source": "agent",
        "category": "cyber",
        "explanation": EXPLANATION,
    }
    assert last["usage"]["input_tokens"] == 12
    assert last["usage"]["output_tokens"] == 3
    assert last["usage"]["cost_usd"] == pytest.approx(12 * 0.001 + 3 * 0.002)
    assert [line["role"] for line in result.record()[:-1]] == ["system", "muninn"]
    assert not any("declined" in line for line in result.record()[:-1])


def test_a_declined_reply_without_stop_details_is_recorded_with_null_category_and_explanation(
    started: Callable[..., Started],
) -> None:
    result = started(anthropic_declined_reply(None))

    assert result.record()[-1]["declined"] == {
        "source": "agent",
        "category": None,
        "explanation": None,
    }
    assert result.node_error() == "the model declined the request"


def test_a_declined_final_structured_answer_fails_the_node_and_is_recorded(
    started: Callable[..., Started],
) -> None:
    result = started(anthropic_text_reply("I looked around."), anthropic_declined_reply())

    assert result.run.status is RunStatus.FAILED
    assert result.requests == 2, "the tool phase and the declined final answer"
    error = result.node_error()
    assert error is not None
    assert error.startswith("the model declined the request (category cyber)")
    *earlier, last = result.record()
    assert last["role"] == "assistant"
    assert last["declined"]["source"] == "agent"
    assert last["declined"]["category"] == "cyber"
    assert last["usage"]["input_tokens"] == 12
    assert [line["role"] for line in earlier] == ["system", "muninn", "assistant", "muninn"]
    assert "declined" not in earlier[2], "the reply before it was answered"
