# 0064. The bundled audit flow takes the hunting limit and names the verifier tools

- Status: accepted
- Date: 2026-11-27
- Issue: #199, #291
- Decided by: Claude, by the rule on #199. On 2026-11-27 the user said that the lines of that rule (30 minutes for a run, 10 minutes of hunting) are Claude's to judge, and decided that the bundled flow takes `bookkeeping: muninn` (0063). Claude then changed the last step of the rule, before any result was read, so that a pass puts the configuration into the bundled flow. The user has not read this text.

## Decision

The bundled `audit` flow sets `hunting_minutes: 10` (0061) and `max_subagents: 8`. Its task text maps the skill's Phase 3 and Phase 5 to `verify_candidates` and `verify_records` (0062). The flow hash of `audit` changes.

## Why

- Three real runs of 2026-11-27 with this configuration (`main` at `b9d0c09`, `openai:gpt-6-luna`) took 14.7 and 15.0 minutes on VAmPI and 12.2 minutes on Shynet. The runs of the day before without it took 54.8, 63.9 and 137.2 minutes.
- The two VAmPI runs matched 9 and 7 of the 11 reference leads. The runs without the limit matched 8 and 9.
- Both lines of the rule that was posted before the runs pass: every run within 30 minutes, and each VAmPI run with 7 leads or more.

## What it costs

- A run ends as `incomplete` when a critic names units that the limit leaves no time to hunt. All three runs did, with 2 or 3 deferred units each.
- The Shynet run matched 2 of 5 leads. The 137-minute run matched 3.
- The runs used the OpenAI API. The bundled flow uses the Codex login, where 8 sub-agents at once were not tried.
- The evidence is two VAmPI runs and one Shynet run, and the reference is another model's run of the skill.
