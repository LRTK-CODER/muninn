# 0015. Run API providers through LangChain's official provider packages

- Status: accepted
- Date: 2026-11-15
- Issue: none
- Decided by: the user on 2026-11-15

## Decision

`anthropic:<model>` and `openai:<model>` run through `langchain-anthropic` and `langchain-openai` with an API key, billed as `Billing.API`. A flow never mentions the key. It comes from `ANTHROPIC_API_KEY` or `OPENAI_API_KEY`, or else from `~/.muninn/auth/api.json`, which `muninn auth login <provider>` writes. muninn does not read `.env`. muninn does not depend on LiteLLM, any-llm, or aisuite.

## Why

- LiteLLM had a PyPI supply-chain compromise on 2026-03-24 (malicious versions 1.82.7 and 1.82.8). This also rules out `langchain-litellm`.
- any-llm and aisuite would need a second agent loop beside the Codex one, which stays on LangChain.
- The official packages wrap each company's own SDK and reuse the current agent loop, tool calls, cost computation, and structured output.
