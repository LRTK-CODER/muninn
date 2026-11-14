# 0009. Use langchain-openai's Codex model and OAuth helpers behind one adapter

- Status: accepted
- Date: 2026-11-15
- Issue: #17
- Decided by: Claude, delegated by the user on 2026-11-14

## Decision

Put the Codex subscription login in `adapters/codex.py`. It wraps `langchain_openai.chat_models.codex._ChatOpenAICodex` and `langchain_openai.chatgpt_oauth` (langchain-openai 1.8, private and experimental), and stores tokens at `~/.muninn/auth/codex.json` (0600) through `_FileChatGPTOAuthTokenProvider(path=...)`. `flow/` receives a plain `BaseChatModel`. The adapter sets `max_retries=0` and `include=["reasoning.encrypted_content"]`, and silences the library's one-time `UserWarning`. Agent nodes use `with_structured_output(method="function_calling")`, or parse `.text` with Pydantic. Pin langchain-openai in `uv.lock`. If the private API breaks or a live check fails, replace the adapter internals with our own `ChatOpenAI` subclass and login. Nothing outside `adapters/` changes.

This path is for personal development use. Before muninn is shared, re-check OpenAI's terms and the "Sign in with ChatGPT" token-sharing program, which uses `api.openai.com/v1/responses` instead of `chatgpt.com/backend-api`.

## Why

- The library already ships what OML's PydanticAI code did: the Codex base URL, `ChatGPT-Account-Id` and `originator` headers, forced `store=false` and `stream=true`, system messages lifted into `instructions`, PKCE login on port 1455, refresh with a cross-process lock, and 0600 atomic writes. Against a fake server, tools and `function_calling` structured output worked, and 6 concurrent refreshes made 1 token request.
- Reimplementing this is about 300 lines of auth and model code that only a live account can verify. The private API is contained in one file and covered by offline tests.
- Defaults that would cost money or fail: the SDK retries a 429 twice (3 attempts), and the default `json_schema` structured output fails on a streamed response.
