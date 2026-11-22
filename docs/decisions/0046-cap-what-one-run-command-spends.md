# 0046. Cap what one run command spends with `--budget`

- Status: accepted
- Date: 2026-11-22
- Issue: #84
- Decided by: Claude. The user chose #84 as the next work on 2026-11-22 and said to go on without asking. The user has not read this text.

## Decision

`muninn run start`, `run resume` and `run rerun` take `--budget <dollars>`. muninn adds up the cost of the model calls that command makes, at the list price it already computes (0012), also for a run billed to a subscription. Before each model call it compares the sum with the budget, and when the sum has reached it the call is not made: the node is recorded as failed, the run as `stopped` with the budget and the amount spent as the reason, and `run resume` continues it.

The budget is an allowance for one command. It is not stored, so a resume with no `--budget` has no cap. If the cost becomes unknown while a budget is set, the run stops before the next model call. Without `--budget` nothing changes. `bench scan` and `bench rerun` do not take it. The design is in `docs/superpowers/specs/2026-11-22-cli-finish-design.md`.

## Why

- The design draft (section 3) asks for a cost cap that stops a run and keeps what it has. 0007 keeps `--budget` a CLI option.
- A total over the whole run would need a stored budget, and a node that stops and runs again loses the cost of its first try in the record, so that total would be wrong.
- The check comes before a call, so a node that has no call left when it crosses the budget keeps its result. The overshoot is one model call at most. A node stopped before a later call loses its work, as it does on a usage limit, because keeping its best answer so far would record a result that skipped checks.
- A cap that keeps running when the cost is unknown is not a cap.
