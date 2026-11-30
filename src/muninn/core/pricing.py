import math
import re
from collections.abc import Mapping
from dataclasses import dataclass

LONG_INPUT_KEY = re.compile(r"input_cost_per_token_above_(\d+)k_tokens")


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Tokens of one model call. `input_tokens` includes the cached ones and the ones written
    to the cache."""

    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    cache_write_tokens: int = 0


@dataclass(frozen=True, slots=True)
class Rates:
    """USD per token. A token written to the cache costs `cache_write`, or `input` when the
    model has no such rate."""

    input: float
    cached_input: float
    output: float
    cache_write: float | None = None

    def cost(self, usage: TokenUsage) -> float:
        uncached = usage.input_tokens - usage.cached_input_tokens - usage.cache_write_tokens
        write_rate = self.input if self.cache_write is None else self.cache_write
        return (
            uncached * self.input
            + usage.cached_input_tokens * self.cached_input
            + usage.cache_write_tokens * write_rate
            + usage.output_tokens * self.output
        )


@dataclass(frozen=True, slots=True)
class LongPromptRates:
    """The rates billed for the whole call when its input exceeds `threshold` tokens."""

    threshold: int
    rates: Rates


@dataclass(frozen=True, slots=True)
class Price:
    rates: Rates
    long_prompt: LongPromptRates | None = None

    def cost(self, usage: TokenUsage) -> float:
        long = self.long_prompt
        if long is not None and usage.input_tokens > long.threshold:
            return long.rates.cost(usage)
        return self.rates.cost(usage)


def parse_prices(data: object) -> dict[str, Price]:
    """Read LiteLLM's model price file, skipping entries that cannot be priced."""
    if not isinstance(data, dict):
        return {}
    prices: dict[str, Price] = {}
    for name, entry in data.items():
        if isinstance(name, str) and isinstance(entry, dict):
            price = _parse_entry(entry)
            if price is not None:
                prices[name] = price
    return prices


class _InvalidRateError(ValueError):
    pass


def _parse_entry(entry: Mapping[str, object]) -> Price | None:
    try:
        return _price_of(entry)
    except _InvalidRateError:
        return None


def _price_of(entry: Mapping[str, object]) -> Price | None:
    input_rate = _rate(entry, "input_cost_per_token")
    output_rate = _rate(entry, "output_cost_per_token")
    if input_rate is None or output_rate is None:
        return None
    cached_rate = _rate(entry, "cache_read_input_token_cost")
    write_rate = _rate(entry, "cache_creation_input_token_cost")
    rates = Rates(
        input_rate, input_rate if cached_rate is None else cached_rate, output_rate, write_rate
    )
    tiers = [match for key in entry if (match := LONG_INPUT_KEY.fullmatch(key))]
    if not tiers:
        return Price(rates)
    if len(tiers) > 1:
        return None
    above = tiers[0].group(1)
    long_input = _rate(entry, f"input_cost_per_token_above_{above}k_tokens")
    if long_input is None:
        return None
    long_cached = _rate(entry, f"cache_read_input_token_cost_above_{above}k_tokens")
    long_output = _rate(entry, f"output_cost_per_token_above_{above}k_tokens")
    long_write = _rate(entry, f"cache_creation_input_token_cost_above_{above}k_tokens")
    return Price(
        rates,
        LongPromptRates(
            threshold=int(above) * 1000,
            rates=Rates(
                long_input,
                long_input if long_cached is None else long_cached,
                output_rate if long_output is None else long_output,
                long_input if long_write is None else long_write,
            ),
        ),
    )


def _rate(entry: Mapping[str, object], key: str) -> float | None:
    if key not in entry:
        return None
    value = entry[key]
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _InvalidRateError(key)
    if not math.isfinite(value) or value < 0:
        raise _InvalidRateError(key)
    return float(value)
