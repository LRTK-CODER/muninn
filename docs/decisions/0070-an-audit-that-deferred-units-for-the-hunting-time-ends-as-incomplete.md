# 0070. An audit that deferred units for the hunting time ends as incomplete

- Status: accepted
- Date: 2026-11-29
- Issue: #308
- Decided by: The user. On 2026-11-29 Claude asked whether an audit that skipped coverage units because its time limit ended may end as complete, and recommended incomplete. The user answered that it is to be set to incomplete. How muninn does it is Claude's, and the user has not read this text.

## Decision

An `audit` node whose hunting time was reached and whose ledger holds a unit deferred for it does not end as `complete`. When the main agent wrote `complete`, muninn sets `run_status` to `incomplete` with the `incomplete_reason` `hunting_time_over`, in the result of the node and in `run-metadata.json`.

In `run-metadata.json` muninn replaces the text of those two values and leaves every other character as the main agent wrote it. A file with no `incomplete_reason` gets it straight after `run_status`.

An audit that the main agent ended as `incomplete` keeps its reason. A hunting time that ended with no unit deferred changes nothing. A unit that the main agent deferred with that reason while time was left changes nothing either.

## Why

- Run `20261127-054614-145c` ended as `complete` with 10 of its 19 units deferred for the hunting time (#308). In the API round of 2026-11-29, run `20261128-162010-4898` ended as `complete` with 4 units deferred for it.
- The first line of `muninn run show` is where a user sees whether an audit covered what it planned.
- The user said on 2026-11-26 that behaviour is fixed in the harness, not by wording. So muninn sets the status itself and does not send the audit back to the main agent for it.
- Two reviews found five problems with writing the whole file out again, among them escapes, a size and numbers that changed. Replacing two values in the text has none of them.

## What it costs

- muninn changes two values of `run-metadata.json`, a file the main agent writes. It does not change `REPORT.md`, so the text of a report can still call the audit complete.
- When the file with the two values would be larger than what the output check reads, the node fails and the file stays as it is.
