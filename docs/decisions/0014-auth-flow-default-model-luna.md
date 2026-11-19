# 0014. Run the bundled auth flow on gpt-5.6-luna

- Status: superseded by 0036
- Date: 2026-11-15
- Issue: none
- Decided by: the user on 2026-11-15

## Decision

The bundled `auth` flow uses `codex:gpt-5.6-luna` instead of `codex:gpt-5.6-sol`. This replaces the default model named in 0007. The benchmark score with Luna is not measured yet.

## Why

- A VAmPI run on Sol reached the ChatGPT Plus usage limit after one and a half nodes (run `20261115-013204-e600`).
- Luna's API list price is $0.20 input and $1.20 output per 1M tokens, against $4.00 and $20.00 for Sol (LiteLLM price file, 2026-11-15).
