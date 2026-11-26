# 0058. muninn decides when an audit is over, whatever status the agent wrote

- Status: accepted
- Date: 2026-11-26
- Issue: #263, #266
- Decided by: The direction is the user's. On 2026-11-26 the user said that from now on problems are not solved with prompts alone and have to be solved with the harness. Claude decided the way and the numbers. The user has not read this text.

## Decision

With `critic_rounds` above 0, what muninn does after the main agent stops no longer depends on the `run_status` the agent wrote. This changes two points of decision 0054: the critic ran only after the agent stopped as `complete`, and unfinished work in the ledger was checked only for a `complete` audit.

Each time the main agent stops and its output passes the check, muninn does this:

1. **It reads the open work from the output folder, with no model call.** Open work is a missing `architecture.md`, a ledger with no unit, a unit that is `planned` or `in_progress`, and a fingerprint that a unit lists with no record in `findings.json`. muninn sends the list back as the next task. It goes on while a round closes at least one item it listed, and stops after two rounds in a row that close none. An audit gets at most 10 such rounds.
2. **With no open work, it runs the final coverage critic** as decision 0054 says, up to `critic_rounds` times.
3. **An audit whose open work is not closed, or whose critic is still not clean, ends as `incomplete`.** muninn accepts an `incomplete` that the agent already wrote. An audit that says `complete` is told to change it, and the node fails if it does not.

In this mode an unfinished unit and a fingerprint with no record are open work, not problems of the output check. The check keeps the problems of a malformed output: a validator that fails, a file muninn cannot read, a `confirmed` record, a record with no ledger unit, an agent that was never started.

The result holds what the gate did: the rounds it sent and what was still open at the end.

With `critic_rounds: 0` nothing changes. The main agent still starts its sub-agents freely (decision 0051), and muninn still does not order the hunt.

## Why

- In the two real runs of 2026-11-26 the main agent ended as `incomplete`, and muninn asked nothing about the work. The VAmPI run ended with 6 `in_progress` units and 10 listed fingerprints with no record. The Shynet run had no open work and lacked only the critic, which never ran (#263).
- The critic of decision 0054 started only when the model wrote `complete`, so the model's choice of a status decided whether muninn checked anything.
- The one fix that changed only the task text (PR #235) made both runs end as `complete` with 1 record each.
- The ledger is the agent's own account of its work, so muninn can read what is unfinished from it without a model call.

Design: section 7 of `docs/superpowers/specs/2026-11-25-audit-gates-design.md`.
