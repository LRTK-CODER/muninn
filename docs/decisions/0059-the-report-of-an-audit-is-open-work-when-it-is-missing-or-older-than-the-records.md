# 0059. The report of an audit is open work when it is missing or older than the records

- Status: accepted
- Date: 2026-11-26
- Issue: #269
- Decided by: Claude, under the user's direction of 2026-11-26 that problems are solved with the harness and not with prompts alone, and under the standing rule to proceed without asking. The user has not read this text.

## Decision

This adds two kinds of open work to decision 0058. They apply with `critic_rounds` above 0.

- **A missing `REPORT.md`.** An audit that stops with no `REPORT.md` in its output folder is sent back for it.
- **A `REPORT.md` older than the records.** At each stop of the main agent muninn remembers two things: the records and the state of each ledger unit, and when `REPORT.md` was last written. When the records or a unit's state changed since the last stop and `REPORT.md` was not written again, the report is open work until it is written again.

"The records and the state of each unit" is the parsed content of `findings.json` and, for each ledger unit, its ID, its status and its fingerprints. A change of order alone is no change, and neither is a change to another field of a unit.

A report and records that changed between the same two stops count as in line. muninn cannot see which was written first. `FINDINGS-DETAIL.md` and `NEEDS-VALIDATION.md` are not looked at.

## Why

- With decision 0058 muninn sends an audit back after it stopped, and a work round or a critic correction changes the records. An agent that wrote its report before that can end with a report that does not match them, and `muninn run show` prints that report. The Codex review of #266 found this.
- The work message asks the agent to bring the reports in line. That is a sentence, and the user's direction is that a sentence alone is not the fix.
- The skill derives the reports from the final records and names a disagreement between prose and JSON as an error. An audit with no report has skipped the skill's last phase.
- The two real runs of 2026-11-26 wrote their reports after the last change to the records. They had no work round.

Design: section 8 of `docs/superpowers/specs/2026-11-25-audit-gates-design.md`.
