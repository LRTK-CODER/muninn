# 0040. Put findings of hardening CWEs in a list of their own

- Status: accepted
- Date: 2026-11-20
- Issue: #137
- Decided by: the user on 2026-11-20 chose the separate list and the CWE table. Claude chose how it is built (a view computed from the CWE, the stored result unchanged). The user did not review this text.

## Decision

A finding whose CWE is in the hardening table is shown in a hardening list, and every other finding in the findings list. Nothing is discarded: the stored `findings/1` result stays one list, and `muninn run show` and the SARIF export say which list a finding is in. The table is 204, 209, 215, 307, 312, 321, 328, 330, 400, 532, 613, 614, 770, 798, 916, 942, 1004, 1021. The design is in `docs/superpowers/specs/2026-11-20-hardening-list-design.md`.

## Why

- The user's direction is that a flaw that gives an attacker nothing alone is not a finding, and is caught when a chain uses it. The user picked the wider of two tables because the entries are kept and a later chain check can promote them.
- In a blind sample review of the findings scored as wrong (#67), two reviewers called 47 of 48 true statements, and each called about 60% of them true but harmless alone.
- Splitting by CWE in code costs no model call and applies to runs already stored. With this table 462 of the 924 findings of `api6-base` move to the hardening list.
