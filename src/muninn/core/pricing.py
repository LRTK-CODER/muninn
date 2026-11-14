from dataclasses import dataclass
from datetime import date

PER_TOKENS = 1_000_000


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Tokens of one model call. `input_tokens` includes the cached ones."""

    input_tokens: int
    cached_input_tokens: int
    output_tokens: int


@dataclass(frozen=True, slots=True)
class Price:
    """API list price of one model in USD per 1M tokens."""

    input_usd: float
    cached_input_usd: float
    output_usd: float
    source: str
    checked: date
    note: str = ""
    long_input_tokens: int | None = None
    long_input_multiplier: float = 1.0
    long_output_multiplier: float = 1.0

    def cost(self, usage: TokenUsage) -> float:
        long = self.long_input_tokens is not None and usage.input_tokens > self.long_input_tokens
        input_scale = self.long_input_multiplier if long else 1.0
        output_scale = self.long_output_multiplier if long else 1.0
        uncached = usage.input_tokens - usage.cached_input_tokens
        return (
            (uncached * self.input_usd + usage.cached_input_tokens * self.cached_input_usd)
            * input_scale
            + usage.output_tokens * self.output_usd * output_scale
        ) / PER_TOKENS


PRICES: dict[str, Price] = {
    "gpt-5.6-sol": Price(
        input_usd=4.00,
        cached_input_usd=0.40,
        output_usd=20.00,
        long_input_tokens=272_000,
        long_input_multiplier=2.0,
        long_output_multiplier=1.5,
        source="https://developers.openai.com/api/docs/models/gpt-5.6-sol.md",
        checked=date(2026, 11, 15),
        note="Promotional price. The page says it ends 2026-11-30 and gives no regular price.",
    ),
}


def price_for(model: str) -> Price | None:
    return PRICES.get(model)
