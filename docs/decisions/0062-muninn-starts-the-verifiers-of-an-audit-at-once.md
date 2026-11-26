# 0062. muninn starts the verifiers of an audit at once

- Status: accepted
- Date: 2026-11-27
- Issue: #199
- Decided by: The direction is the user's: on 2026-11-26 that an hour is too long for one run, and that problems are solved in the harness, not with prompts alone. On 2026-11-27 the user said to carry out the next items of the handoff. Claude decided the way. The user has not read this text.

## Decision

With `bookkeeping: muninn`, the main agent of an audit gets two more tools. Each takes one prompt and attachments, starts one sub-agent for each target, and runs them together up to `max_subagents`.

- `verify_candidates` starts a `general` verifier for each fingerprint that a unit lists with no record. muninn adds the checks of the units that list it and the candidate's entry from the reply of the hunter that owns the unit. A reply with the same fingerprint is applied by the rules of `apply_reply`. A reply with another fingerprint is not applied.
- `verify_records` starts a `research` verifier for each `needs_validation` or `confirmed` record. muninn adds the record. muninn applies no replacement: the main agent decides, as the skill says.
- Both return one summary, with a line for each target. `spawn_subagent` and `apply_reply` stay for a single verifier.

The design is `docs/superpowers/specs/2026-11-27-audit-run-time-design.md`.

## Why

- The skill tells the parent to launch the record verifiers in parallel. In the Shynet run `20261126-153202-ff0a`, 104 of the 134 replies of the main agent that started sub-agents started one.
- In the VAmPI run `20261126-153159-dea1`, 34 candidate verifiers ran over 482 seconds and 25 record verifiers over 392 seconds, and the main agent called `apply_reply` 60 times.
- The verdict stays with the verifiers and the main agent. muninn only starts them and copies what `apply_reply` already copies (0060).
