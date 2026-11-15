# 0011. Compute cost from a price table in core, and store unknown as NULL

- Status: superseded by 0012
- Date: 2026-11-15
- Issue: none
- Decided by: Claude, delegated by the user on 2026-11-15

## Decision

API list prices live in one table, `PRICES` in `muninn/core/pricing.py`, keyed by model name. Each entry holds USD per 1M tokens for input, cached input, and output, the long-prompt threshold and multipliers, the source URL, the date checked, and a note. `Transcript` prices each assistant message from its usage (`input_tokens`, and `input_token_details.cache_read` as the cached part of the input) and sums the result. The runner writes the sum to `node_runs.cost_usd`. This changes the `cost_usd` column of 0006 from NOT NULL DEFAULT 0 to nullable.

`cost_usd` is NULL when the cost is unknown: the model has no entry in `PRICES`, or a reply carried no usage. A node that made no model call costs 0. A run total is unknown if any node is unknown. The CLI prints `unknown`, never `$0.00`. `muninn.db` files from before this change are migrated when the store opens: `cost_usd` becomes nullable, and rows with tokens and a stored 0 become NULL because that 0 only meant "not computed".

The only entry is `gpt-5.6-sol`, from https://developers.openai.com/api/docs/models/gpt-5.6-sol.md, checked 2026-11-15: input $4.00, cached input $0.40, output $20.00. A prompt over 272K input tokens is billed at 2x input and 1.5x output for the whole request. That price is promotional. The page says it ends 2026-11-30 and does not state the regular price, so the entry must be rechecked then. Cache writes (1.25x input) are not priced, because the usage data does not report them.

## Why

- The table is in `core` because `flow` computes the cost and may not import `adapters`. It is plain data with no provider SDK.
- Costs vary per call (cache hits, the long-prompt threshold), so they are priced per message and summed, not recomputed from node totals.
- A NOT NULL column with a default of 0 cannot tell "free" from "not priced", and every run before this change has that 0.
