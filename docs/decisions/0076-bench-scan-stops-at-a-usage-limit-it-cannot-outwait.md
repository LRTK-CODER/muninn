# 0076. bench scan stops at a usage limit it cannot outwait

- Status: accepted
- Date: 2026-11-30
- Issue: #359
- Decided by: Claude, in the delegated run of 2026-11-30. It narrows decision 0021, which Claude also decided. The user has not read this text.

## Decision

`muninn bench scan` still waits 20 minutes and resumes a run that a usage limit stopped, at most 12 times (decision 0021). Two cases end without a wait and leave the run stopped:

- The limit says when access comes back, and that time is later than the waits the scan has left. The scan prints that time and stops.
- The audit of the run kept its result (decision 0073). Such a run cannot be resumed, so the scan reports the case as stopped and stops.

A later scan that finds a run with a kept result as the newest run of a case is as before: the resume is refused, the case is reported as failed with that refusal, and the scan goes on to the next case.

## Why

- The limit of an Anthropic account can come back days later (#354). Waiting four hours and resuming twelve times cannot outwait it.
- A resume of a run with a kept result is refused, so a wait before it gains nothing, and "failed" misnames a run that is stopped.
- The time comes from the error that stopped the run, as data. The scan does not read it out of the text of the stop reason, and nothing new is saved with the run.

## What it costs

- A limit that names no time is waited for as before.
- A later scan does not start a new run for a case whose newest run kept its result. `--again` does.
