from datetime import UTC, datetime
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from langchain_core.messages.ai import UsageMetadata

from demo import create_project
from muninn.adapters.run_store import LocalRunStore
from muninn.core.models import Run, RunStatus
from muninn.flow.transcript import Transcript
from sample_prices import sample_price

RUN_ID = "20261114-153012-7f3a"


@pytest.fixture
def store(muninn_home: Path, tmp_path: Path) -> LocalRunStore:
    store = LocalRunStore(muninn_home)
    project = create_project(store, tmp_path)
    store.save_run(
        Run(
            id=RUN_ID,
            project=project.name,
            flow_name="demo",
            flow_sha256="f" * 64,
            source_snapshot=project.source_snapshot,
            status=RunStatus.RUNNING,
            started_at=datetime.now(UTC),
        )
    )
    return store


def reply(input_tokens: int, output_tokens: int, cached: int | None = None) -> AIMessage:
    metadata = UsageMetadata(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens,
    )
    if cached is not None:
        metadata["input_token_details"] = {"cache_read": cached}
    return AIMessage(content="ok", usage_metadata=metadata)


def test_cached_tokens_are_priced_at_the_cached_rate_and_kept_in_the_usage_line(
    store: LocalRunStore,
) -> None:
    transcript = Transcript(store, RUN_ID, "list", price=sample_price("gpt-5.6-sol"))

    transcript.add("assistant", reply(1_000, 100, cached=600))
    transcript.add("assistant", reply(2_000, 50))

    first, second = store.read_messages(RUN_ID, "list")
    assert first["usage"] == {
        "input_tokens": 1_000,
        "output_tokens": 100,
        "cached_input_tokens": 600,
        "cost_usd": pytest.approx((400 * 4 + 600 * 0.4 + 100 * 20) / 1e6),
    }
    assert second["usage"]["cost_usd"] == pytest.approx((2_000 * 4 + 50 * 20) / 1e6)
    assert "cached_input_tokens" not in second["usage"]
    assert transcript.cost_usd == pytest.approx(
        (400 * 4 + 600 * 0.4 + 100 * 20 + 2_000 * 4 + 50 * 20) / 1e6
    )
    assert (transcript.input_tokens, transcript.output_tokens) == (3_000, 150)


def test_a_model_without_a_price_leaves_the_cost_unknown_but_counts_tokens(
    store: LocalRunStore,
) -> None:
    transcript = Transcript(store, RUN_ID, "list")

    transcript.add("assistant", reply(100, 10))

    assert transcript.cost_usd is None
    assert transcript.input_tokens == 100
    assert "cost_usd" not in store.read_messages(RUN_ID, "list")[0]["usage"]


def test_a_reply_without_usage_makes_the_cost_unknown(store: LocalRunStore) -> None:
    transcript = Transcript(store, RUN_ID, "list", price=sample_price("gpt-5.6-sol"))

    transcript.add("assistant", reply(100, 10))
    transcript.add("assistant", AIMessage(content="no usage"))
    transcript.add("assistant", reply(100, 10))

    assert transcript.cost_usd is None


def test_a_node_that_made_no_model_call_costs_zero(store: LocalRunStore) -> None:
    assert Transcript(store, RUN_ID, "list", price=sample_price("gpt-5.6-sol")).cost_usd == 0
