# 0065. Audit runs are scored against the dev answers by sink and by any place

- Status: accepted
- Date: 2026-11-27
- Issue: #304
- Decided by: The direction is the user's: on 2026-11-27 the user said to carry out the improvements of that day's retrospective, and scoring `audit` runs against the dev answers was the first of them. Claude chose the two readings. The user has not read this text. Whether one of them becomes how the benchmark scores audit runs stays the user's decision (#137).

## Decision

`benchmarks/audit` scores an audit run against the dev answers with no model call, in two readings. By sink: a record with the verdict `confirmed` or `needs_validation` is one item at the last entry of its trace, and it is right when that place lies within 10 lines of a scored vulnerable answer in the same file that no earlier record took. By any place: a record is right when any of its trace or evidence entries lies in such an answer. A change to the audit flow is read by the reading by sink. The product scorer, `bench run` and `bench report` are unchanged.

## Why

- A record of the skill has no CWE. The product scorer needs one, so a model would have to assign it, and the score would then move with that model.
- Until now a change was read by how many leads of another model's run a model judge paired, and the judge moves a result by about 1 of 11.
- The reading by any place is close to its ceiling on VAmPI. It gives the seven stored API runs since 2026-11-26 an F3 between 0.86 and 1.00, and four of them find 15 of 15 answers. The reading by sink gives the same runs an F3 between 0.41 and 0.72.

## What it costs

- The reading by sink understates a record that merges one root cause across several places, because the answers are one for each place. The reading by any place overstates.
- Neither reading checks the kind of flaw.
- The answers count hardening gaps, which the skill leaves out by design.
