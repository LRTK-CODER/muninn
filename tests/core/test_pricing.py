import pytest

from muninn.core.pricing import TokenUsage, parse_prices
from sample_prices import sample_price, sample_prices

SOL = sample_price("gpt-5.6-sol")
SONNET = sample_price("claude-sonnet-5-5")


def usage(input_tokens: int, cached: int, output_tokens: int) -> TokenUsage:
    return TokenUsage(input_tokens, cached, output_tokens)


def test_uncached_input_cached_input_and_output_are_priced_separately() -> None:
    assert SOL.cost(usage(200_000, 80_000, 10_000)) == pytest.approx(0.712)
    assert SONNET.cost(usage(1_000_000, 400_000, 100_000)) == pytest.approx(1.2 + 0.04 + 1.0)


def test_a_prompt_over_the_threshold_pays_the_long_prompt_rates_for_the_whole_call() -> None:
    cost = SOL.cost(usage(300_000, 100_000, 10_000))

    assert cost == pytest.approx(200_000 * 8e-6 + 100_000 * 8e-7 + 10_000 * 3e-5)
    assert cost == pytest.approx(1.98)


def test_a_prompt_at_the_threshold_pays_the_normal_rates() -> None:
    assert SOL.cost(usage(272_000, 0, 0)) == pytest.approx(272_000 * 4e-6)
    assert SOL.cost(usage(272_001, 0, 0)) == pytest.approx(272_001 * 8e-6)


def test_no_tokens_cost_nothing() -> None:
    assert SOL.cost(usage(0, 0, 0)) == 0


def test_a_model_without_a_cache_rate_bills_cached_input_at_the_input_rate() -> None:
    assert sample_price("no-cache-discount").cost(usage(1_000, 400, 0)) == pytest.approx(1_000e-6)


def test_a_long_prompt_tier_without_extra_rates_keeps_the_normal_output_rate() -> None:
    price = sample_price("long-prompt-without-extras")

    assert price.cost(usage(200_001, 0, 10)) == pytest.approx(200_001 * 2e-6 + 10 * 3e-6)


def test_a_free_model_is_priced_at_zero() -> None:
    assert sample_price("free-model").cost(usage(1_000, 0, 1_000)) == 0


def test_entries_that_cannot_be_priced_are_left_out_and_the_rest_are_kept() -> None:
    prices = sample_prices()

    for name in (
        "sample_spec",
        "text-embedding",
        "text-cost",
        "negative-cost",
        "two-tiers",
        "negative-cache-rate",
        "text-long-output-rate",
        "not-an-object",
    ):
        assert name not in prices
    assert {"gpt-5.6-sol", "claude-sonnet-5-5", "free-model"} <= prices.keys()


def test_a_price_file_that_is_not_an_object_gives_no_prices() -> None:
    assert parse_prices([1, 2]) == {}
    assert parse_prices(None) == {}
