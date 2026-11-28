# 0068. muninn starts the hunters of an audit at once

- Status: accepted
- Date: 2026-11-28
- Issue: #306
- Decided by: The user decided to build it. On 2026-11-28 Claude asked whether muninn should start the hunters of the bundled `audit` at once and recommended it, and the user answered with four times the Korean letter that stands for yes. Claude reads that as yes to this one question and to nothing else. The shape of the tool, the option and the order are Claude's, and the user has not read this text.

## Decision

An `audit` node gets the flow option `hunters`, `agent` (the default) or `muninn`. `muninn` needs `bookkeeping: muninn`. With it:

- The main agent gets `hunt_units`. It takes one prompt and attachments, starts one `general` hunter for each `planned` unit in the order the units were added, and runs them together up to `max_subagents`. muninn adds the hunter's agent ID and the unit's assignment from the ledger to each prompt. Each hunter goes down the path of `spawn_subagent` with `units`: the unit is claimed, the reply is checked and applied, and the tool returns one summary.
- `spawn_subagent` takes no `units`. A hunter whose unit muninn claims and whose reply muninn applies starts through `hunt_units` only.
- `hunt_units` takes no list of units. The main agent defers a unit it does not want hunted.

The main agent still decides what is planned and when a wave starts. muninn now decides how the units are split among the hunters and which wait for a slot, which 0061 left with the main agent. The design is `docs/superpowers/specs/2026-11-28-audit-hunters-at-once-design.md`. No bundled flow takes the option now. Section 6 of the design has the rounds that come first.

## Why

- In three VAmPI runs of the bundled flow on the Codex login (2026-11-27) every reply of the main agent held one `spawn_subagent` call. 4, 3 and 2 hunters ran one after another before the hunting limit, and the runs found 3, 2 and 4 of the 15 answers. Two API runs with the same options ran up to 8 and 3 hunters at once and found 9 and 10 (#306).
- In the same three Codex runs the main agent called `verify_candidates` and `verify_records` once each. A tool that starts the sub-agents at once is used on that path.
- The skill counts one unit as roughly one hunter assignment.
- The user said on 2026-11-26 that behaviour is fixed in the harness, not by wording.

## What it costs

- One hunter runs for each unit. The ledgers of the two API runs hold 22 and 21 units, where the Codex runs started 4, 3 and 2 hunters and the API runs 16 and 7. How much more subscription usage a run takes was not measured.
- The main agent no longer writes a prompt for each hunter. The unit's entry in the ledger carries the assignment.
- muninn does not know the skill's priority order. When the hunting limit cuts a wave, the hunters that have not started do not start, and those are the units that were added last. Hunters that start at the moment the limit ends are cut in no fixed order.
- A sub-agent that the main agent starts by hand with an ID of the form `hunter-<n>`, in the same reply as `hunt_units`, can take an ID the tool had picked. That hunter does not start, its unit stays planned, and the reply of the tool says so.
- `apply_reply` still applies a hunter's reply of a sub-agent that the main agent started with `spawn_subagent`. That path is not closed.
