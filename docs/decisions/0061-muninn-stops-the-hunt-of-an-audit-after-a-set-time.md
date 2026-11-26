# 0061. muninn stops the hunt of an audit after a set time

- Status: accepted
- Date: 2026-11-27
- Issue: #199
- Decided by: The direction is the user's: on 2026-11-26 that an hour is too long for one run, and that problems are solved in the harness, not with prompts alone. On 2026-11-27 the user said to carry out the next items of the handoff. Claude decided the way and the numbers. The user has not read this text.

## Decision

An `audit` node gets the flow option `hunting_minutes`, a positive number with no default. It needs `bookkeeping: muninn`. The clock starts when the node starts. After that many minutes:

- muninn refuses a `spawn_subagent` call that gives `units`. A hunter that is running ends as before.
- muninn sets every `planned` unit to `deferred` with the reason `hunting_time_over`, and a unit that `add_units` adds later is deferred at once.
- `reassign_unit` is refused, and so is `apply_reply` for a hunter's reply from a sub-agent that started after the limit.
- muninn does not run its final coverage critic. It still sends back the other open work.
- The result of the node says what the limit was, whether it was reached, how many units muninn deferred and how many hunters it refused.

The limit sets when the hunt ends. muninn still does not decide what is hunted or in what order (0054, 0060). The design is `docs/superpowers/specs/2026-11-27-audit-run-time-design.md`. No bundled flow takes the option now. Section 6 of the design has the runs and the rule that come first.

## Why

- The skill's `standard` profile repeats the hunt until a critic names nothing more, and the `gpt-6-luna` critic names a unit or two nearly every time. In the VAmPI run `20261126-153159-dea1` the hunt took 33 of 65 minutes, and 26 of them were 10 rounds of one or two hunters.
- In three VAmPI runs of 2026-11-26, every record that the blind matcher paired with a reference lead came from a hunter that had finished within 15, 10 and 5 minutes.
- On Shynet (`20261126-153202-ff0a`, 137 minutes) 82 minutes came after muninn's own critic first sent the audit back.
- The skill lets time force an early stop when the untouched units are deferred and the report says so.
