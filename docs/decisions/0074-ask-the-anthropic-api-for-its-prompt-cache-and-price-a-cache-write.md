# 0074. Ask the Anthropic API for its prompt cache and price a cache write

- Status: accepted
- Date: 2026-11-30
- Issue: #349
- Decided by: The user said on 2026-11-30 to start issue 349, which Claude had proposed. Where the marker goes and how a cache write is priced are Claude's, and the user has not read this text.

## Decision

Every request of the Anthropic API adapter carries `cache_control: {"type": "ephemeral"}` as a top-level value. The API then puts the cache breakpoint on the last block it can cache and moves it as the conversation grows. The messages are sent as before, and the cache lives five minutes from its last use.

A price has a rate for tokens written to the cache. It is `cache_creation_input_token_cost` of the price file, and the input rate for a model that has none. A reply's cost is the input outside the cache at the input rate, the tokens read from the cache at the cached rate, the tokens written to it at the write rate, and the output at the output rate. The usage line of a conversation's record holds the written tokens as `cache_write_tokens`.

The design is in `docs/superpowers/specs/2026-11-30-anthropic-prompt-cache-design.md`.

## Why

- muninn sent no cache marker, so every call paid the full input price for the whole conversation it sent again. The audit of 2026-11-30 on `claude-sonnet-5-5` cost $15.22 for 6489251 input tokens. The skill's own run on the same app and model read 29617709 tokens from the cache and cost 11.36 dollars at list price.
- A marker at the top of the request changes no message, so the start of a conversation stays the same from request to request. Anthropic's guide names it as the default for a conversation of many turns. One line of the adapter sends it.
- A write to the cache costs more than plain input, 1.25 times on `claude-sonnet-5-5`. Booked at the input rate, the spending book would hold less than the bill and a cap would stop late.

## What it costs

- A conversation of one call pays the write rate and reads nothing.
- When the main agent of an audit waits for its sub-agents longer than five minutes, the cache of the main conversation is gone and the next call writes the whole conversation again. The cache that lives an hour costs twice the input rate for each write and is not used.
- A summary changes the conversation, so the call after it reads nothing from the cache. The last call of an agent node, which asks for the structured answer without the tools, reads nothing either.
- The call that makes a summary carries the marker like every other call. The record of a conversation has no usage line for that call, so what it reads from the cache and writes to it is in the cost of the node and not in the record.
- A request to another endpoint that speaks the Anthropic API carries the marker too, and muninn has no option to leave it out. An endpoint or a model that does not take the marker refuses the request.
- Sub-agents that start together cannot read each other's cache, and no marker sits on the system prompt that they share.
- The real cost of these is not measured yet. One real audit run after the merge is to show the tokens read from the cache and written to it.
