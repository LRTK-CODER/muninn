# 0004. Test strategy

- Status: accepted
- Date: 2026-11-14
- Issue: #2

## Decision

| Tier | What | When |
|---|---|---|
| Default | `core` unit tests (pytest, `hypothesis` for invariants), agent nodes with a fake chat model whose reply depends on the conversation, LangGraph resume and rerun tests with a fresh checkpointer per test, tool nodes with a fake runner and an `argv()` builder | every PR |
| `docker` | tool nodes in real containers | on demand and nightly in CI |
| `live` | at most 5 real LLM calls, mostly through the Codex subscription, one or two API-key connection checks on the cheapest model, under $1 per month | by hand only |
| Benchmarks | `muninn bench`, not under pytest | on demand |

The default run cannot spend money. `-m "not live"` sits in `addopts`, a `live` test also needs `--run-live`, an autouse fixture removes API keys from the environment, and `pytest-socket` blocks the network except `127.0.0.1`.

No recorded HTTP cassettes.

## Why

- Tests check that an input gives an output. Benchmarks measure how often the model is right.
- A fake model whose reply depends on the conversation failed when tool output changed, as intended. Stock LangChain fake models lack `bind_tools` and `with_structured_output`.
- A recorded cassette replayed a stale answer after a prompt change. Re-recording on every prompt change costs money.
- A 28-test sample suite ran in 0.84s.
