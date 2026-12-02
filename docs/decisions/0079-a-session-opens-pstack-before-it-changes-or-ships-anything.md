# 0079. A session opens pstack before it changes or ships anything

- Status: accepted
- Date: 2026-12-02
- Issue: none (design `docs/superpowers/specs/2026-12-02-pstack-session-gate-design.md`)
- Decided by: Claude, after the owner said on 2026-12-02 that the skipped development process must be fixed first, under the owner's rule of 2026-11-27 that working rules are fixed with a hook or a checked command. The owner has not read this text.

## Decision

`devgates.pstack open <playbook>` records, for the session in `CLAUDE_CODE_SESSION_ID`, that pstack was opened and which playbook steps apply. The command hook refuses commits, pushes, pull requests, posts, merges, round freezes and starts, and edits of the repository outside `.audit/` and `docs/handoff/` for a session with no record. `devgates.merge` refuses while a step is neither done nor skipped with a reason.

## Why

- On 2026-12-02 a restarted session did not open pstack, and an earlier session opened it without listing or following the steps. A paid run started on an unmeasured estimate.
- The process was text that nothing checked. The owner asked for checks, not more text.
