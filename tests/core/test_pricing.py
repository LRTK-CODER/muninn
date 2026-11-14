from datetime import date

import pytest

from muninn.core.pricing import PRICES, TokenUsage, price_for

SOL = PRICES["gpt-5.6-sol"]


def usage(input_tokens: int, cached: int, output_tokens: int) -> TokenUsage:
    return TokenUsage(input_tokens, cached, output_tokens)


def test_uncached_input_cached_input_and_output_are_priced_separately() -> None:
    cost = SOL.cost(usage(200_000, 80_000, 10_000))

    assert cost == pytest.approx(120_000 * 4 / 1e6 + 80_000 * 0.4 / 1e6 + 10_000 * 20 / 1e6)
    assert cost == pytest.approx(0.712)


def test_a_prompt_over_the_threshold_pays_the_long_context_rates_for_the_whole_call() -> None:
    cost = SOL.cost(usage(300_000, 100_000, 10_000))

    assert cost == pytest.approx((200_000 * 4 + 100_000 * 0.4) * 2 / 1e6 + 10_000 * 20 * 1.5 / 1e6)
    assert cost == pytest.approx(1.98)


def test_a_prompt_at_the_threshold_pays_the_normal_rates() -> None:
    assert SOL.cost(usage(272_000, 0, 0)) == pytest.approx(272_000 * 4 / 1e6)
    assert SOL.cost(usage(272_001, 0, 0)) == pytest.approx(272_001 * 8 / 1e6)


def test_no_tokens_cost_nothing() -> None:
    assert SOL.cost(usage(0, 0, 0)) == 0


def test_a_model_without_a_price_is_unknown_not_free() -> None:
    assert price_for("scripted") is None
    assert price_for("gpt-5.6-sol") is SOL


def test_every_price_names_its_source_and_when_it_was_checked() -> None:
    for price in PRICES.values():
        assert price.source.startswith("https://")
        assert price.checked <= date.today()
