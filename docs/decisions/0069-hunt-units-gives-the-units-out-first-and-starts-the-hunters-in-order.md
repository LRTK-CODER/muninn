# 0069. `hunt_units` gives the units out first and starts the hunters in order

- Status: accepted
- Date: 2026-11-29
- Issue: #335
- Decided by: Claude, in a run the user delegated. The user has not read this text. It adds to decision 0068, which records what the user decided about the tool.

## Decision

With `hunters: muninn`:

- `hunt_units` works in two steps. First it gives every planned unit to a new hunter with one change of the ledger, in the order of the handles. Each hunter is sent its unit as that change left it. Then the hunters take their turns in the same order, up to `max_subagents` at once.
- A hunter takes its turn only when it has a free slot. It gets its number then, and the hunting time is read at that moment. Once the time is over, that hunter and every hunter after it do not start. Their units are deferred with one change of the ledger, as soon as the time is seen to be over.
- The first model calls of hunters that take their turns together are not ordered.
- From the moment a unit is given until its hunter has returned, `update_unit` refuses to change it.
- `apply_reply` refuses a hunter's reply. A hunter's reply is applied only for a hunter that `hunt_units` started. The instructions of the main agent and the description of the tool say so.

With either value of `hunters`, an agent ID that muninn picks for a sub-agent of `hunt_units`, `verify_candidates` or `verify_records` is held from the moment it is picked. `spawn_subagent` refuses it, also when its sub-agent never started.

## Why

Issue #335 lists five edges that two reviews of `hunt_units` named and #334 left open.

- A unit could change between the moment `hunt_units` read it and the moment a waiting hunter claimed it. That hunter was sent one assignment and settled another. Giving all units out at once closes the time between the two, and the refusal of `update_unit` keeps a unit as its hunter was sent it.
- Hunters that started at the moment the hunting time ended were cut in no fixed order. Now the hunters that do not start are always those of the units added last.
- A sub-agent started by hand in the same reply could take an ID the tool had picked, and that hunter or verifier did not start.
- Each hunter skipped after the limit read the ledger again.
- A sub-agent started with `spawn_subagent` and applied with `apply_reply` was a second way to hunt a unit, one hunter at a time. The design of 0068 names a second way as the thing to avoid.

## What it costs

- A call of `update_unit` in the same reply as `hunt_units` is applied when it comes before the units are given, and refused when it comes after. The main agent reads the refusal only after `hunt_units` has returned.
- A unit cannot be hunted by a sub-agent with its own prompt. It goes through `hunt_units`, whose prompt all hunters of the call share.
- No test of the order at the limit fails before the change. The structure that hands the hunters their turns is tested alone.
- 0068 lists three costs that no longer hold: the order at the limit, an ID taken by hand, and the open path through `apply_reply`.
