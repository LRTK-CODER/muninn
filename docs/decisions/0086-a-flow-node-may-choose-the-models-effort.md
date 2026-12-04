# 0086. A flow node may choose the model's effort

- Status: accepted
- Date: 2026-12-04
- Issue: #306
- Decided by: Claude, after the owner said on 2026-12-04 to go ahead with Claude's plan for the shallow Codex path. The owner has not read this text.

## Decision

An agent node and an audit node may set `effort` to `low`, `medium`, `high` or `xhigh`. muninn carries it on the model spec to the provider: the Codex login and the OpenAI API send it as the reasoning effort, the Anthropic API as `output_config.effort`. An audit node's sub-agents get the node's effort. Without it every provider sends what it sent before, Anthropic `medium` (decision 0083). This adds to decision 0083, which the owner decided, and does not replace it: its default stands. No bundled flow sets it, so no flow hash and no bundled behaviour changes.

## Why

- On Shynet the Codex login's hunters made 4 to 15 tool calls and wrote under 2k output tokens each, even with muninn's own hunter brief (run `20261204-003720-6ebc`); muninn sent no reasoning effort, so the backend default applied.
- muninn holds no table of the efforts each model accepts, so a flow that asks a model for an effort it refuses fails at that model's first call.
- A setting in the flow file lets a measurement change the effort without changing the bundled flows; a bundled flow takes it only through a round's verdict.
