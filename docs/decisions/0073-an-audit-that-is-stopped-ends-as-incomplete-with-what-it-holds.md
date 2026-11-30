# 0073. An audit that is stopped ends as incomplete with what it holds

- Status: accepted
- Date: 2026-11-30
- Issue: #348
- Decided by: The user said on 2026-11-30 to start issue 348, which Claude had proposed. The design is Claude's, and the user has not read this text.

## Decision

When the main conversation of an `audit` node cannot go on, muninn tries to end the audit itself. This holds for a failed model call, a usage limit, the budget of the run and the spending cap.

The output folder must hold work to keep: a record in `findings.json`, or a unit of the ledger that a hunt ended as `covered`, `candidate` or `blocked`. Then muninn sets `run_status` in `run-metadata.json` to `incomplete` with the `incomplete_reason` `model_call_failed`, `usage_limit_reached`, `budget_reached` or `spending_cap_reached`, and runs the output check that every stop of the main agent gets. The node ends as succeeded with that result when the check finds no problem. The result names the error that stopped the audit in `stopped_by`, and `muninn run show` prints it under the line that says the audit ended incomplete.

Otherwise the error is raised as before and the node fails. That is so when `run-metadata.json` is missing or cannot be read, when there is nothing to keep, when the check finds a problem, and when a validator could not run. An audit with nothing to keep leaves the folder as it was. An audit that already says `incomplete` with a reason keeps both.

The API adapter reads a reply that says `You have reached your specified API usage limits` as a usage limit, with the time the reply gives for the return of access.

The design is in `docs/superpowers/specs/2026-11-30-audit-kept-result-design.md`.

## Why

- Run `20261129-223225-ea0f` failed on its last model call, at a usage limit of the Anthropic account. All 32 sub-agents had ended, and the records, the ledger and the report were on disk. The node kept none of it, and a resume runs an audit node again from the start.
- The audit design names `incomplete` with a reason as one of the two ends of the skill, and a node that ends so is a success. muninn already writes that state itself for the hunting time (0070).
- The output check is the one every stop gets, so nothing is kept that the check refuses. 0046 lets a stopped node lose its work because keeping it would record a result that skipped the checks. Here the checks run.
- To go on from where a node stopped, the runner would have to restore a conversation in its middle. The audit design left that for later.

## What it costs

- A run whose audit the budget or a usage limit stopped ended as `stopped`. When muninn can end the audit, the node now succeeds and the run goes on, so a run of the bundled `audit` flow ends as `succeeded` with exit code 0. This narrows 0046 for audit nodes. `run resume` has nothing to continue on such a run.
- The rounds for open work and the final coverage critic do not run for such an audit. `REPORT.md` stays as the main agent left it, so it can be older than the records or missing.
- An interrupt still fails the node and keeps nothing.
- The usage limit of the Anthropic account is known by the words of its message. The reply carries no other mark, so a change of those words turns it back into an ordinary failed call.
