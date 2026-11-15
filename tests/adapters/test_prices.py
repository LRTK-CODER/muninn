import json
import os
import time
from pathlib import Path

import httpx
import pytest

from muninn.adapters.prices import load_prices
from sample_prices import sample_prices_text

DAY = 24 * 60 * 60


class Fetcher:
    def __init__(self, text: str | Exception = "") -> None:
        self.text = text or sample_prices_text()
        self.calls = 0

    def __call__(self) -> str:
        self.calls += 1
        if isinstance(self.text, Exception):
            raise self.text
        return self.text


def cache_file(home: Path) -> Path:
    return home / "prices" / "litellm.json"


def age(home: Path, seconds: float) -> None:
    moment = time.time() - seconds
    os.utime(cache_file(home), (moment, moment))


@pytest.fixture
def warnings() -> list[str]:
    return []


def test_the_first_load_fetches_and_caches_the_file(tmp_path: Path, warnings: list[str]) -> None:
    fetch = Fetcher()

    prices = load_prices(tmp_path, warnings.append, fetch)

    assert prices["gpt-5.6-sol"].rates.input == 4e-6
    assert fetch.calls == 1
    assert json.loads(cache_file(tmp_path).read_text())["gpt-5.6-sol"]["input_cost_per_token"]
    assert warnings == []


def test_a_cache_under_a_day_old_is_used_without_fetching(
    tmp_path: Path, warnings: list[str]
) -> None:
    load_prices(tmp_path, warnings.append, Fetcher())
    age(tmp_path, DAY - 60)
    fetch = Fetcher()

    prices = load_prices(tmp_path, warnings.append, fetch)

    assert "claude-sonnet-5-5" in prices
    assert fetch.calls == 0


def test_a_cache_over_a_day_old_is_refreshed(tmp_path: Path, warnings: list[str]) -> None:
    load_prices(tmp_path, warnings.append, Fetcher())
    age(tmp_path, DAY + 60)
    newer = json.dumps({"gpt-new": {"input_cost_per_token": 1e-6, "output_cost_per_token": 2e-6}})
    fetch = Fetcher(newer)

    prices = load_prices(tmp_path, warnings.append, fetch)

    assert list(prices) == ["gpt-new"]
    assert fetch.calls == 1
    assert list(json.loads(cache_file(tmp_path).read_text())) == ["gpt-new"]
    assert time.time() - cache_file(tmp_path).stat().st_mtime < DAY


def test_a_failed_refresh_uses_the_stale_cache_and_says_so(
    tmp_path: Path, warnings: list[str]
) -> None:
    load_prices(tmp_path, warnings.append, Fetcher())
    age(tmp_path, 3 * DAY)

    prices = load_prices(tmp_path, warnings.append, Fetcher(httpx.ConnectError("offline")))

    assert "gpt-5.6-sol" in prices
    assert len(warnings) == 1
    assert "offline" in warnings[0]
    assert "using the cache from" in warnings[0]
    assert time.time() - cache_file(tmp_path).stat().st_mtime > 2 * DAY


def test_without_a_cache_a_failed_fetch_leaves_every_model_unpriced(
    tmp_path: Path, warnings: list[str]
) -> None:
    prices = load_prices(tmp_path, warnings.append, Fetcher(httpx.ConnectError("offline")))

    assert prices == {}
    assert len(warnings) == 1
    assert "no model can run without prices" in warnings[0]
    assert not cache_file(tmp_path).exists()


@pytest.mark.parametrize("body", ["<html>rate limited</html>", "[1, 2]"])
def test_a_fetched_file_that_is_not_a_price_object_does_not_replace_the_cache(
    tmp_path: Path, warnings: list[str], body: str
) -> None:
    load_prices(tmp_path, warnings.append, Fetcher())
    age(tmp_path, 2 * DAY)

    prices = load_prices(tmp_path, warnings.append, Fetcher(body))

    assert "gpt-5.6-sol" in prices
    assert len(warnings) == 1
    assert "gpt-5.6-sol" in json.loads(cache_file(tmp_path).read_text())


def test_a_corrupt_cache_is_fetched_again(tmp_path: Path, warnings: list[str]) -> None:
    cache_file(tmp_path).parent.mkdir(parents=True)
    cache_file(tmp_path).write_text("{not json")
    fetch = Fetcher()

    prices = load_prices(tmp_path, warnings.append, fetch)

    assert "gpt-5.6-sol" in prices
    assert fetch.calls == 1


def test_a_cache_that_cannot_be_written_warns_and_still_prices_the_run(
    tmp_path: Path, warnings: list[str]
) -> None:
    (tmp_path / "prices").write_text("in the way")

    prices = load_prices(tmp_path, warnings.append, Fetcher())

    assert "gpt-5.6-sol" in prices
    assert len(warnings) == 1
    assert "could not cache model prices" in warnings[0]


def test_a_refresh_leaves_no_staging_file_behind(tmp_path: Path, warnings: list[str]) -> None:
    load_prices(tmp_path, warnings.append, Fetcher())

    assert [p.name for p in cache_file(tmp_path).parent.iterdir()] == ["litellm.json"]
