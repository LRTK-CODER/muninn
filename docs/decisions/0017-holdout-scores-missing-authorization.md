# 0017. The holdout set scores missing authorization checks

- Status: accepted
- Date: 2026-11-16
- Issue: #45
- Decided by: the user on 2026-11-16

## Decision

The holdout set scores whether muninn finds endpoints that require login but lack a permission, role, ownership, or tenant check. Its answer format has one entry per endpoint: method, path, a verdict (vulnerable or protected), and evidence. The exact keys go into `tests/data/benchmark/FORMAT.md` when the node that judges authorization is designed. This replaces the part of 0010 that made the holdout import wait for a data flow answer format.

Whether the authentication scores on VAmPI and crAPI hold is checked separately, by importing the remaining OML authentication answers into the dev set (0010).

## Why

- A non-development agent counted the holdout answers by kind: 4 projects, 9 vulnerable endpoints, and 13 protected ones. All 9 require login and miss an authorization check. None is reachable without login (Issue #45).
- `endpoint-auth/1` only says whether an endpoint requires login, so it would call all 22 `authenticated` and find none of the 9. The holdout set cannot test the authentication scores.
- Judging authorization extends the current flow by one step after `auth`. It does not need a data flow engine.
