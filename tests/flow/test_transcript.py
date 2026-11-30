from datetime import UTC, datetime
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.messages.ai import UsageMetadata

from demo import create_project
from muninn.adapters.run_store import LocalRunStore
from muninn.core.models import Run, RunStatus
from muninn.core.usage import Usage, UsageWindow
from muninn.flow.agent import _send_back
from muninn.flow.failed_calls import ModelDeclinedError
from muninn.flow.ports import CallSource, NodeProgress, RunEvent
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


def reply(
    input_tokens: int,
    output_tokens: int,
    cached: int | None = None,
    details: dict[str, int | None] | None = None,
) -> AIMessage:
    metadata = UsageMetadata(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens,
    )
    if cached is not None:
        metadata["input_token_details"] = {"cache_read": cached}
    if details is not None:
        metadata["input_token_details"] = details  # type: ignore[typeddict-item]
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


CACHE_WRITE_REPLIES = {
    "under cache_creation": {"cache_read": 2_000, "cache_creation": 1_000},
    "under the two lifetimes": {
        "cache_read": 2_000,
        "cache_creation": 0,
        "ephemeral_5m_input_tokens": 1_000,
        "ephemeral_1h_input_tokens": 0,
    },
    "split over both lifetimes": {
        "cache_read": 2_000,
        "cache_creation": 0,
        "ephemeral_5m_input_tokens": 400,
        "ephemeral_1h_input_tokens": 600,
    },
    "with a lifetime that is None": {
        "cache_read": 2_000,
        "ephemeral_5m_input_tokens": 1_000,
        "ephemeral_1h_input_tokens": None,
    },
}


@pytest.mark.parametrize("details", CACHE_WRITE_REPLIES.values(), ids=CACHE_WRITE_REPLIES.keys())
def test_tokens_written_to_the_cache_are_priced_at_the_write_rate_and_kept_in_the_usage_line(
    details: dict[str, int | None], store: LocalRunStore
) -> None:
    transcript = Transcript(store, RUN_ID, "list", price=sample_price("claude-sonnet-5-5"))

    transcript.add("assistant", reply(3_010, 5, details=details))

    (line,) = store.read_messages(RUN_ID, "list")
    assert line["usage"] == {
        "input_tokens": 3_010,
        "output_tokens": 5,
        "cached_input_tokens": 2_000,
        "cache_write_tokens": 1_000,
        "cost_usd": pytest.approx(0.00277),
    }
    assert transcript.cost_usd == pytest.approx(0.00277)


def test_a_reply_that_wrote_nothing_to_the_cache_has_no_write_count_in_its_usage_line(
    store: LocalRunStore,
) -> None:
    transcript = Transcript(store, RUN_ID, "list", price=sample_price("claude-sonnet-5-5"))

    transcript.add("assistant", reply(3_010, 5, details={"cache_read": 3_000, "cache_creation": 0}))

    (line,) = store.read_messages(RUN_ID, "list")
    assert "cache_write_tokens" not in line["usage"]
    assert line["usage"]["cost_usd"] == pytest.approx(10 * 2e-6 + 3_000 * 1e-7 + 5 * 1e-5)


def test_a_reply_without_usage_makes_the_cost_unknown(store: LocalRunStore) -> None:
    transcript = Transcript(store, RUN_ID, "list", price=sample_price("gpt-5.6-sol"))

    transcript.add("assistant", reply(100, 10))
    transcript.add("assistant", AIMessage(content="no usage"))
    transcript.add("assistant", reply(100, 10))

    assert transcript.cost_usd is None


def test_a_node_that_made_no_model_call_costs_zero(store: LocalRunStore) -> None:
    assert Transcript(store, RUN_ID, "list", price=sample_price("gpt-5.6-sol")).cost_usd == 0


def test_progress_carries_the_usage_the_model_reports_at_that_moment(store: LocalRunStore) -> None:
    window = UsageWindow(300, 0.63, datetime(2026, 11, 15, 12, 0, tzinfo=UTC))
    readings: list[Usage | None] = [None, (window,)]
    events: list[RunEvent] = []
    transcript = Transcript(
        store,
        RUN_ID,
        "list",
        price=sample_price("gpt-5.6-sol"),
        observer=events.append,
    )
    transcript.usage = lambda: readings.pop(0)

    transcript.add("assistant", reply(10, 1))
    transcript.add("assistant", reply(10, 1))

    assert [e.usage for e in events if isinstance(e, NodeProgress)] == [None, (window,)]


def test_feedback_answers_a_tool_call_whose_arguments_could_not_be_parsed(
    store: LocalRunStore,
) -> None:
    transcript = Transcript(store, RUN_ID, "list", price=sample_price("gpt-5.6-sol"))
    cut_off = AIMessage(
        content="",
        invalid_tool_calls=[
            {
                "name": "Files",
                "args": '{"files": [',
                "id": "call_1",
                "error": "cut off",
                "type": "invalid_tool_call",
            }
        ],
    )

    _send_back(transcript, cut_off, "fix it")

    [sent] = transcript.messages
    assert isinstance(sent, ToolMessage)
    assert sent.tool_call_id == "call_1"


def test_a_declined_reply_is_recorded_and_counted_but_does_not_join_the_messages(
    store: LocalRunStore,
) -> None:
    transcript = Transcript(store, RUN_ID, "list", price=sample_price("gpt-5.6-sol"))
    transcript.add("muninn", HumanMessage("the task"))
    declined = AIMessage(
        content="",
        usage_metadata=UsageMetadata(input_tokens=100, output_tokens=4, total_tokens=104),
    )

    transcript.declined(ModelDeclinedError(declined, "cyber", "Not allowed."), CallSource.AGENT)

    assert [message.text for message in transcript.messages] == ["the task"]
    last = store.read_messages(RUN_ID, "list")[-1]
    assert (last["role"], last["content"]) == ("assistant", "")
    assert last["declined"] == {
        "source": "agent",
        "category": "cyber",
        "explanation": "Not allowed.",
    }
    assert (transcript.model_calls, transcript.input_tokens, transcript.output_tokens) == (
        1,
        100,
        4,
    )
