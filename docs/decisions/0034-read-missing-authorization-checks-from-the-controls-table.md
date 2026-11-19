# 0034. Read missing authorization checks from the controls table and score them

- Status: accepted
- Date: 2026-11-19
- Issue: #83
- Decided by: Claude, under the rule for unattended progress. The user decided in 0017 what the holdout set scores, and in 0028 that the access cells of the controls table stay usable for this. The user has not read this text and can overrule it.

## Decision

An endpoint lacks an authorization check when the controls table says `login` is `present` and `ownership` or `role` is `missing`. No node is added. Authorization answers live in `<set>/authorization/<case>.json`, one entry per endpoint: method, path, a verdict (`vulnerable` or `protected`), and evidence. `muninn bench run` prints an Authorization table from the last `endpoint-controls/1` result of a run. A flow `authorize` (`endpoints`, `auth`, `controls`) produces that result. Running the holdout set is not part of this decision. The user decides it. The design is in `docs/superpowers/specs/2026-11-19-authorization-score-design.md`.

## Why

- 0028 kept the cells `login`, `ownership`, and `role` for this, so the smallest version needs no new model call.
- The dev set has no authorization answers per endpoint, and the holdout answers must not steer the design. A new node could not be tuned on anything.
- A count on 27 stored tables, with no model call: every listed endpoint is in its table, the `login` cell equals the `auth` result on all but 1 of 2029 endpoints, 30.8% of the `missing` ownership or role cells sit at a dev answer of their CWEs, and the endpoints the rule claims differ a lot between runs of one app. The design records these limits.
