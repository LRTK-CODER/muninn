# 0081. A conversation on an Anthropic model summarizes at 400,000 tokens

- Status: accepted
- Date: 2026-12-02
- Issue: #350
- Decided by: Claude, after the owner said on 2026-12-02 to go ahead with the cost fixes of issue 350. The owner has not read this text.

## Decision

A model from the Anthropic API path whose context window is 1,000,000 tokens carries a summary trigger of 400,000 tokens, and the agent engine uses it. muninn knows those models from a list of names. Every other model, an Anthropic model that is not on the list included, keeps the engine's trigger of 100,000 tokens.

## Why

- In run `20261201-232420-2eb9` (Sonnet 5.5, $20.02), 17 summaries cost $5.32 and the caches they broke cost $2.38 more to write again. A summary reads none of the cache.
- Sonnet 5.5 has a 1,000,000-token window and reads cache at $0.10 per million tokens: reading 100,000 cached tokens costs $0.01 a call, a summary $0.25 to $0.50.
- The bundled flows run on the Codex login, so their behaviour does not change.
- A 200,000-token model such as Claude Haiku 4.5 would reach its window before a 400,000-token trigger and fail; the Codex review of this change showed it. A model missing from the list keeps the old trigger, so a new model is safe until it is added.
