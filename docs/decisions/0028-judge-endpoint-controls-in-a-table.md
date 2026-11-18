# 0028. Judge each endpoint control in a table before finding vulnerabilities

- Status: accepted
- Date: 2026-11-18
- Issue: #103
- Decided by: the user on 2026-11-18 (detection performance before the next feature, a verdict per endpoint and control, only the dev vulnerability score for now with #83 after it, a new table node with fixed control keys, three verdicts, evidence lines and no prose, naming what each endpoint does, and at most twice the current time and cost). Claude proposed the rest in the design, and the user approved the design on 2026-11-18: the 13 controls, the `kinds` values and their rules, the verdict thresholds, and measuring the table size first.

## Decision

A new `controls` node between `auth` and `vulnerabilities` writes `endpoint-controls/1`. For every listed endpoint it names what the endpoint does (`kinds`) and gives each of 13 fixed controls a verdict, `present`, `missing`, or `not_applicable`, with evidence lines. muninn checks the table in code (0016). The `vulnerabilities` node receives the `missing` cells and turns them into findings, and `findings/1` does not change.

The node enters the `scan` and `detect` flows only if the paired dev comparison (0025) says keep: a mean F3 gain of +0.03 or more with a 95% interval above 0, and time and cost per app at most twice the current. The design is in `docs/superpowers/specs/2026-11-18-endpoint-controls-design.md`.

## Why

- In the 27 runs labeled `sweep-d5431cc`, 54 of 247 dev answers were missed in all three runs of their app. That is 70% of the misses of one run, so repeating runs does not reach them.
- 35 of those 54 sit within 10 lines of another finding, and 7 of the 9 answer classes found under 25% of the time are already in the prompt checklist. The model reaches the place and knows the kind, but it does not judge every kind at every place.
- muninn can check a table with fixed cells in code. It cannot check notes in the conversation.
