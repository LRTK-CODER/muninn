# 0063. The bundled audit flow takes bookkeeping by muninn

- Status: accepted
- Date: 2026-11-27
- Issue: #282
- Decided by: The user, on 2026-11-27, after Claude explained what the option does and what the runs showed. Claude had suggested it. The rule that Claude wrote before the runs gave no verdict twice, so it was the user's to decide.

## Decision

The bundled `audit` flow sets `bookkeeping: muninn` (0060). Its task text maps the parent's duties of the skill to the ledger tools, in the words the real runs of 2026-11-26 used. The flow hash of `audit` changes.

The flow does not take the hunting limit of 0061, and its task text does not name the verifier tools of 0062. Both wait for the rule on #199.

## Why

- Two VAmPI runs with the option (`20261126-143524-7ab4`, `20261126-153159-dea1`) made 254 and 230 model calls of the main agent. The two runs without it made 613 and 505. Both pairs matched 8 and 9 of the 11 leads.
- In the runs with the option the main agent wrote neither JSON file as text.
- The rule could not give a verdict. Its line "at least half of the records match a lead" cannot be met with more than 22 records, and the runs wrote 18 and 25.
- One limit: those runs were made before the verifier tools of 0062 existed. With them the main agent of the bundled flow sees two more tools.
