# 0085. One more final critic at most, and the main agent may decline a covered gap

- Status: accepted
- Date: 2026-12-03
- Issue: #350
- Decided by: Claude, after the owner said on 2026-12-03 to go ahead with the fixes Claude recommended from the gap study of issue 350. The owner has not read this text.

## Decision

The bundled `audit` flow sets `critic_rounds: 1`: muninn sends the final coverage critic's gaps back at most once and runs the critic once more. With `bookkeeping: muninn` the main agent gets `decline_gap`: it declines a missing unit of the reply muninn sent back as already covered, naming one or more ledger units that are `covered` or `candidate` and a reason. muninn refuses a decline that names a unit in any other state. A declined gap is not a ledger unit. The next critic is told the declined gaps, their covering units and reasons, and a missing unit with the same surface, boundary, subsystem and attack class counts as declined, so a reply whose missing units are all declined is clean for the gate and for decision 0078. The result's `coverage_critic.declined` lists each decline and `muninn run show` counts them. Reassign IDs, open work, the report check and decisions 0070 and 0078 are unchanged.

## Why

- In run `20261202-151237-71af` the final critic ran three times; the gate cost 4.08 dollars and 13.2 of 48.3 minutes with no new record, and the run ended incomplete.
- The main agent could only add a named unit or set it out of scope. In the skill's run on Claude Code, the parent judged its second final-clean item already recorded, ran no hunter, and ended complete.
