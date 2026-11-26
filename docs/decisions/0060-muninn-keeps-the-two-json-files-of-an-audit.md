# 0060. muninn keeps the two JSON files of an audit, and the agent changes them through tools

- Status: accepted
- Date: 2026-11-26
- Issue: #199
- Decided by: The direction is the user's: on 2026-11-25 that a tool has to make a weak model work, and on 2026-11-26 that problems are solved in the harness, not with prompts alone. On 2026-11-26 the user delegated the work and said to carry on without asking. Claude decided the way and the numbers. The user has not read this text.

## Decision

An `audit` node gets the flow option `bookkeeping`, with the values `agent` (the default, today's behaviour) and `muninn`. With `bookkeeping: muninn`:

- muninn owns `coverage-ledger.json` and `findings.json`. `write_file` and `edit_file` refuse them.
- The main agent changes them with tools that take structured input (`add_units`, `apply_reply`, `reassign_unit`, `update_unit`, `put_record`, `remove_record`) and reads them with `ledger_overview`.
- Every change is sorted and run through the skill's two validators before it is saved. A change that fails is refused, and the file stays as it was.
- muninn remembers each sub-agent's last reply by `agent_id`. `apply_reply` copies a hunter's unit results into the ledger and a verifier's record into the findings, by the skill's own rules. A sub-agent that is started with `units` has those units marked before it starts and its reply applied when it returns.
- muninn does not decide what is hunted, which units of a critic are accepted, or a verdict. It does not hold the order of the hunt.

The design is `docs/superpowers/specs/2026-11-26-audit-bookkeeping-design.md`. The option goes into the bundled `audit` flow only after the comparison in its section 5.

## Why

- In the VAmPI run of 2026-11-26 (`20261126-105701-7a9e`, 99 minutes), 355 of the main agent's first 545 model calls only touched files in `/output` or ran a validator. The count was taken at minute 90, and the run ended with 613 model calls. They took 1,760 of 2,800 seconds of main model time. 12 of the 150 edits there failed.
- The skill describes these duties of the parent as copies by fixed rules. A weak model does them slowly, and sometimes wrongly, as text edits.
- A flow option changes the flow hash, so runs of the two ways count as different versions (0035).
