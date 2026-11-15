import json
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from muninn.core.pricing import Price, parse_prices

LITELLM_PRICES_URL = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
)
MAX_CACHE_AGE = timedelta(days=1)
FETCH_TIMEOUT_SECONDS = 20

Fetcher = Callable[[], str]


def fetch_litellm_prices() -> str:
    response = httpx.get(LITELLM_PRICES_URL, timeout=FETCH_TIMEOUT_SECONDS, follow_redirects=True)
    response.raise_for_status()
    return response.text


def load_prices(
    home: Path, warn: Callable[[str], None], fetch: Fetcher | None = None
) -> dict[str, Price]:
    """Model prices from the cache under `home`, refreshed when older than a day.

    A failed refresh falls back to the stale cache. With no cache, no model has a price.
    """
    path = home / "prices" / "litellm.json"
    cached = _read_cache(path)
    if cached is not None and _age(path) < MAX_CACHE_AGE:
        return parse_prices(cached)
    try:
        fetched = _download(fetch or fetch_litellm_prices)
    except (httpx.HTTPError, OSError, ValueError, TypeError) as error:
        if cached is None:
            warn(f"could not fetch model prices ({error}); no model can run without prices")
        else:
            warn(f"could not refresh model prices ({error}); using the cache from {_date(path)}")
        return parse_prices(cached)
    try:
        _write_cache(path, fetched)
    except OSError as error:
        warn(f"could not cache model prices ({error})")
    return parse_prices(fetched)


def _download(fetch: Fetcher) -> dict[str, object]:
    data = json.loads(fetch())
    if not isinstance(data, dict):
        raise TypeError("the price file is not a JSON object")
    return data


def _read_cache(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_cache(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", dir=path.parent, suffix=".part", delete=False, encoding="utf-8"
    ) as partial:
        json.dump(data, partial)
    Path(partial.name).replace(path)


def _fetched_at(path: Path) -> datetime:
    return datetime.fromtimestamp(path.stat().st_mtime, UTC)


def _age(path: Path) -> timedelta:
    return datetime.now(UTC) - _fetched_at(path)


def _date(path: Path) -> str:
    return _fetched_at(path).astimezone().strftime("%Y-%m-%d")
