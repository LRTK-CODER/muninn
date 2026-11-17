# 0024. Build CLI-first, the minimum version of each feature first

- Status: accepted
- Date: 2026-11-17
- Issue: none
- Decided by: the user on 2026-11-17

## Decision

muninn is developed through the CLI only for now, and the web screens come later. Each feature is built as its minimum version first and upgraded later. Stage 1 is the report stage (#79) alone. Features to build later are registered as issues with the `roadmap` label, and the owner picks the next one. Each feature goes through an approved design, its issues, and one `/pstack:poteto-mode` run. The process is in `docs/superpowers/specs/2026-11-17-development-process-design.md`.

## Why

- The process was not clear. On 2026-11-17 the instructions named only the score and the cost as the goal, so the work chose score experiments and left out the report stage the owner wanted.
- Feature work done as one issue per pull request finished quickly that day (pull requests #75 to #78).
- With the report stage, muninn can be used end to end from the CLI. The other features are not needed for that.
