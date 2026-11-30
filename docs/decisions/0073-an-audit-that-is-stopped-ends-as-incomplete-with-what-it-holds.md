# 0073. An audit that is stopped ends as incomplete with what it holds

- Status: accepted
- Date: 2026-11-30
- Issue: #348
- Decided by: The user said on 2026-11-30 to start issue 348, which Claude had proposed. Claude's first design ended the node as succeeded with the incomplete result. The user read that on the same day and said that a run a limit stopped should not end as succeeded. The user agreed to this: the result is kept, the run ends as it did before, and a resume is refused. The rest of this text is Claude's, and the user has not read it.

## Decision

When the main conversation of an `audit` node cannot go on, muninn keeps what the audit holds as the result of the node, and the node and the run end as they did before. This holds for a failed model call, a usage limit, the budget of the run and the spending cap.

The output folder must hold work to keep: a record in `findings.json`, or a unit of the ledger that a hunt ended as `covered`, `candidate` or `blocked`. Then muninn sets `run_status` in `run-metadata.json` to `incomplete` with the `incomplete_reason` `model_call_failed`, `usage_limit_reached`, `budget_reached` or `spending_cap_reached`, and runs the output check that every stop of the main agent gets. When the check finds no problem, muninn saves the result of the node. The result names the error that stopped the audit in `stopped_by`. For an audit that runs the stop gate it also holds the open work: the rounds muninn had sent before the stop, and what the output folder showed as open when the audit was stopped.

Then the error is raised as before. The node ends as failed with that error. The run ends as `stopped` for a usage limit, the budget and the spending cap, and as `failed` for a failed model call, with the reason and the exit code it had before. No later node runs.

A kept result is read like the result of an audit that ended incomplete. `muninn run show` prints its lines and its report, and under the line that says the audit ended incomplete it prints what stopped it. `muninn run export --format audit` copies its folder. A command reads the saved result of an audit node when the node succeeded or when the result has `stopped_by`.

`muninn run resume` refuses a run whose audit node holds a kept result and names a new run. The line a run prints at its end does the same in place of the resume command. `muninn run rerun` from a later node refuses such a run too: no later node runs on the result of a node that failed.

Nothing is kept when `run-metadata.json` is missing or cannot be read, when there is nothing to keep, when the check finds a problem, and when a validator could not run. An audit with nothing to keep leaves the folder as it was. An audit that already says `incomplete` with a reason keeps both.

The API adapter reads a reply that says `You have reached your specified API usage limits` as a usage limit, with the time the reply gives for the return of access. That part is pull request #354.

The design is in `docs/superpowers/specs/2026-11-30-audit-kept-result-design.md`.

## Why

- Run `20261129-223225-ea0f` failed on its last model call, at a usage limit of the Anthropic account. All 32 sub-agents had ended, and the records, the ledger and the report were on disk. The node kept none of it, and a resume runs an audit node again from the start.
- The user said that a run a limit stopped should not end as succeeded. Such an audit did not run to its end: the rounds for open work and the final coverage critic do not run for it.
- The output check is the one every stop gets, so nothing is kept that the check refuses. 0046 lets a stopped node lose its work because keeping it would record a result that skipped the checks. Here the checks run.
- A resume empties the output folder of an audit node and runs the node again from the start, so it would erase the kept result. A new run leaves the old one as it is.
- To go on from where a node stopped, the runner would have to restore a conversation in its middle. The audit design left that for later.

## What it costs

- A node that failed can now hold a result. This narrows 0046 for audit nodes.
- `run resume` ran a stopped audit again from the start. It now refuses when the audit kept a result.
- `benchmarks.audit.score` refuses a run that did not succeed, so a kept result is not scored. `benchmarks.audit table` reads the saved result of a node whatever its status, so it prints the facts of a kept result.
- When the output check finds a problem after the run state was set, nothing is kept and the folder still says `incomplete` with muninn's reason.
- The rounds for open work and the final coverage critic do not run for such an audit. `REPORT.md` stays as the main agent left it, so it can be older than the records or missing.
- An interrupt still fails the node and keeps nothing.
- The usage limit of the Anthropic account is known by the words of its message. The reply carries no other mark, so a change of those words turns it back into an ordinary failed call.
