# 0012. Take model prices from LiteLLM's price file

- Status: accepted
- Date: 2026-11-15
- Issue: #37
- Decided by: Claude, delegated by the user on 2026-11-15

## Decision

Model prices come from `model_prices_and_context_window.json` in BerriAI/litellm (MIT outside `litellm/enterprise`), not from a table in our code. The `litellm` package is not a dependency. muninn fetches the file at the start of `run start` and `run resume`, caches it at `$MUNINN_HOME/prices/litellm.json`, and refreshes it when the cache is more than one day old. A failed refresh uses the stale cache. With no cache, no model has a price, so its cost is unknown (never $0) and the run proceeds. Both cases print a warning on stderr.

`core/pricing.py` parses the file at the boundary into `Price` (input, cached input, and output USD per token, plus the rates for a prompt above a threshold such as 272K tokens). It skips entries that lack input or output cost, have invalid values, or have more than one long-prompt tier. A model is looked up by the exact name from its spec (`gpt-5.6-sol`, `claude-sonnet-5-5`). Both exist as top-level keys, so no provider-prefix fallback is used. The hand-written `PRICES` table is deleted.

The unknown-cost rules of 0011 stay: `cost_usd` is NULL when unknown, and a run total is unknown if any node is. Costs already stored in `node_runs` are not recomputed.

## Why

- Prices change often. Maintaining them by hand cost research time on every new model.
- The file has 5,992 entries, including the OpenAI and Anthropic models muninn uses. Its `gpt-5.6-sol` price matches the official page (Issue #37).
- The `litellm` package declares 115 dependencies. The JSON file alone needs none, and `httpx` is already a dependency.
