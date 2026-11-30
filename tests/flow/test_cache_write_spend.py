import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from demo import SCHEMAS, create_project, write_flow
from fake_api import anthropic_text_reply, anthropic_text_reply_with_usage, fake_api
from muninn.adapters.api import ApiProvider
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.providers import ProviderTable
from muninn.adapters.run_store import LocalRunStore
from muninn.adapters.spend_book import LocalSpendBook
from muninn.core.flow import load_flow
from muninn.core.models import RunStatus
from muninn.flow.runner import Engine
from sample_prices import sample_prices

CACHE_REPLY = {
    "input_tokens": 10,
    "cache_read_input_tokens": 2000,
    "cache_creation_input_tokens": 1000,
    "cache_creation": {"ephemeral_5m_input_tokens": 1000, "ephemeral_1h_input_tokens": 0},
    "output_tokens": 5,
}


def spend_amounts(home: Path) -> list[float | None]:
    with closing(sqlite3.connect(home / "spend.db")) as conn:
        return [usd for (usd,) in conn.execute("SELECT usd FROM spend ORDER BY rowid")]


def test_a_reply_that_wrote_to_the_cache_is_booked_at_the_write_rate_in_the_spending_book(
    muninn_home: Path, tmp_path: Path
) -> None:
    store = LocalRunStore(muninn_home)
    project = create_project(store, tmp_path)
    flow = write_flow(tmp_path / "flow", "anthropic:claude-sonnet-5-5")
    whole = flow.read_text(encoding="utf-8")
    flow.write_text(whole[: whole.index("  - id: auth")], encoding="utf-8")
    with fake_api() as server, open_checkpointer(muninn_home) as saver:
        server.replies += [
            anthropic_text_reply_with_usage("hi", CACHE_REPLY),
            anthropic_text_reply('{"files": ["README.md"]}'),
        ]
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
            prices=sample_prices(),
            spend_book=LocalSpendBook(muninn_home),
        )

        run = engine.start(project, load_flow(flow, SCHEMAS))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    first_reply = 10 * 2e-6 + 2000 * 1e-7 + 1000 * 2.5e-6 + 5 * 1e-5
    structured_answer = 10 * 2e-6 + 5 * 1e-5
    assert spend_amounts(muninn_home) == [
        pytest.approx(first_reply),
        pytest.approx(structured_answer),
    ]
    assert first_reply == pytest.approx(0.00277)
    usage_lines = [line["usage"] for line in store.read_messages(run.id, "list") if "usage" in line]
    assert usage_lines[0]["cache_write_tokens"] == 1000
    assert usage_lines[0]["cached_input_tokens"] == 2000
    assert "cache_write_tokens" not in usage_lines[1]
