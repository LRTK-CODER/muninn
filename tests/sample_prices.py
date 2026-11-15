import json
from pathlib import Path

from muninn.core.pricing import Price, parse_prices

SAMPLE_PRICES_FILE = Path(__file__).parent / "data" / "prices" / "litellm_sample.json"


def sample_prices_text() -> str:
    return SAMPLE_PRICES_FILE.read_text(encoding="utf-8")


def sample_prices() -> dict[str, Price]:
    return parse_prices(json.loads(sample_prices_text()))


def sample_price(model: str) -> Price:
    return sample_prices()[model]
