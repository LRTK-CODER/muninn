# 0066. muninn keeps a spending ledger and stops at a standing cap

- Status: accepted
- Date: 2026-11-27
- Issue: #313
- Decided by: The user. On 2026-11-27 Claude laid out two places for the spending cap (the command that starts runs, or muninn itself) and recommended muninn. The user answered "go ahead". Claude reads that as choosing muninn. The shape of the ledger, the commands and the JSON form are Claude's, and the user has not read this text.

## Decision

muninn writes what each model reply billed to an API cost into a ledger in its home, at the moment it counts the reply. Before each model call on a provider that has a cap, it compares the ledger's total for that provider with the cap. When the total has reached the cap the call is not made, and the run stops the way `--budget` stops it (0046): `stopped`, with the cap and the amount as the reason, and `run resume` continues it.

The owner sets a cap with `muninn spend cap <provider> <dollars>` and sees the totals with `muninn spend status`. With no cap nothing changes. A call billed to a subscription is not written. `--budget` stays as it is. The design is in `docs/superpowers/specs/2026-11-27-process-gates-design.md`, section 4.1.

## Why

- A cap in the command that starts runs holds only for runs started through it. On 2026-11-27 the ceilings of two rounds ($12 and $5) were stated on issues, and the per-run budgets would have allowed $22 and $13.50.
- Every reply's cost is computed in one place (`Transcript.count`) and every command builds its engine in one place (`open_engine`), so the cap also covers `bench scan`, `bench rerun` and an `audit` run with no `--budget`, which had no limit.
- 0046 did not store a total because a node that stops and runs again loses the cost of its first try in the run record. The ledger is written when the reply is counted, so it keeps that cost.
- The user said on 2026-11-26 that behaviour is fixed in the harness, not by wording, and on 2026-11-27 that the same holds for the rules Claude works by.
