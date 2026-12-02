# 0083. Anthropic calls send effort medium

- Status: accepted
- Date: 2026-12-03
- Issue: #350
- Decided by: the owner, on 2026-12-03, when Claude asked whether muninn's effort should match the skill's run on Claude Code. Claude wrote this text; the owner has not read it.

## Decision

Every request muninn sends to the Anthropic API carries `output_config` with `effort: medium`. Thinking is not sent, so Claude Sonnet 5.5 runs its default adaptive thinking. OpenAI and the Codex login are unchanged.

## Why

- Claude Code sent `effort: medium` on every call of the skill's run that muninn is compared with; muninn sent none, so Sonnet 5.5 ran at its default, high.
- muninn's calls emitted more output per call than the skill's (gap study of issue 350). The comparison should run both at the same setting.
- A lower effort may miss findings; the confirm run of issue 350 measures it.
