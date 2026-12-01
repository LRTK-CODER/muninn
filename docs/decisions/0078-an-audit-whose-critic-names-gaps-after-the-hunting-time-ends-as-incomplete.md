# 0078. An audit whose critic names gaps after the hunting time ends as incomplete

- Status: accepted
- Date: 2026-12-01
- Issue: #350
- Decided by: Claude, after the owner asked on 2026-12-01 for the improvement work that the Shynet comparison called for. It follows decision 0070, which the user decided for units deferred for the hunting time. The user has not read this text.

## Decision

When the final coverage critic's last reply names missing units or units to reassign, and muninn sends it nothing back because the hunting time is over, an audit whose main agent wrote `complete` ends as `incomplete` with the reason `coverage_critic_not_clean`. muninn sets the result of the node and the two values of `run-metadata.json`, as it does for the hunting time. The reasons of the hunting time, of a declined hunter and of a declined verifier come first. A reason the main agent wrote itself stays. `REPORT.md` is not changed.

## Why

- On 2026-11-30 the audit on Claude Sonnet 5.5 on Shynet reached its hunting time, its critic's last reply named 4 missing units, muninn sent nothing back, and the result said `complete`. The skill's run on the same app planned 23 units over 6 waves; muninn's planned 11 over 2.
- Before the hunting time, a critic that is not clean after its last round already ends the audit as incomplete with this reason. After the hunting time the same gap was dropped without a word.

## What it costs

- More audits that reach the hunting time end as incomplete. The units the critic named are not added to the ledger: the result counts them, and the critic's reply is in the run record.
