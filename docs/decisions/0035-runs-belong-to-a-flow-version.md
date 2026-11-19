# 0035. Runs belong to a flow version

- Status: accepted
- Date: 2026-11-19
- Issue: #123
- Decided by: Claude under the owner's standing instruction to proceed without asking. The owner has not read this.

## Decision

A run belongs to the version of the flow named by its stored `flow_sha256`. Commands never mix versions inside one label, say so when a rerun uses another version, and never start a scan only because the version changed.

- `bench scan` without a label skips a case whose runs of the flow all have another hash and says `scanned with another flow version`. `--again` scans it with the current flow.
- `bench scan --label` and `bench rerun --as` stop before any model call when the label already holds runs of the same flow name with another hash.
- `run rerun` and `bench rerun` print how the flow they use differs from the flow of each source run, without prompt text, and go on.

## Why

- The hash covers prompt text, models, tools and `repeat`, so it changes often. A scan started by a changed hash would spend the owner's model budget without being asked.
- A label that holds two versions gives an average of two things. A rerun exists to apply a changed flow, so it reports the change and does not refuse.
- Before this, the commands found runs by flow name, so the second pass of `detect` and `scan` (decision 0031) was counted as part of one-pass runs.
