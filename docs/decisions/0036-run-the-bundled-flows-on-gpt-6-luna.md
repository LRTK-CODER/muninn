# 0036. Run the bundled flows on gpt-6-luna

- Status: accepted
- Date: 2026-11-20
- Issue: none
- Decided by: the user on 2026-11-20

## Decision

The five bundled flows (`auth`, `authorize`, `detect`, `detect-controls`, `scan`) use `codex:gpt-6-luna` instead of `codex:gpt-5.6-luna`. This replaces 0014. The user chose to switch without measuring two passes of the `vulnerabilities` node on `gpt-6-luna` first.

## Why

- The user decided to move to `gpt-6-luna`. Measurement runs have used it since 2026-11-19.
- Known when deciding, from one pass over the 9 dev apps, 3 runs each, through the OpenAI API: `gpt-6-luna` had recall 72.2%, precision 57.9% and F3 0.705. `gpt-5.6-luna` had 69.0%, 70.5% and 0.69. The precision of `gpt-6-luna` is under the 62% line.
- Not measured: two passes on `gpt-6-luna`, and a dev run where `gpt-6-luna` also made the `endpoints` and `auth` results.
