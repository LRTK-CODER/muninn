# 0035. Runs belong to a flow version

- Status: accepted
- Date: 2026-11-19
- Issue: #123
- Decided by: Claude under the owner's standing instruction to proceed without asking. The owner has not read this.

## Decision

A run belongs to the version of the flow named by its stored `flow_sha256`. Commands never mix versions inside one label, never count or resume a run of another version, say so when a rerun uses another version, and never start a scan only because the version changed.

- `bench scan` and `bench rerun` count only runs of the current version. Without a label, a case that has runs of the flow but none of the current version is skipped with the action `only runs of another flow version`, whatever the status of those runs. `--again` scans it with the current flow.
- With a label, `bench scan` and `bench rerun --as` check every stored run under the label whose flow name is this flow's name, in any project. A run of another version stops the whole command with a non-zero exit. The check runs before the first start and again before every start or rerun. It is not atomic. Two processes started close together can each start one run before either sees the other. There is no lock.
- A rerun records the flow that produced it. The nodes before `--from` are the ones the source run had, with the model they ran with. The nodes from `--from` on are the new flow. The hash is the hash of that recorded flow. A rerun whose earlier nodes match the new flow records the new flow unchanged.
- `run rerun` and `bench rerun` print how the recorded flow differs from the flow of each source run, without prompt text. They print separately the changes that were not applied because the nodes before `--from` keep the results of the source run. They go on.

## Why

- The hash covers prompt text, models, tools and `repeat`, so it changes often. A scan started by a changed hash would spend the owner's model budget without being asked.
- A label that holds two versions gives an average of two things. A rerun exists to apply a changed flow, so it reports the change and does not refuse.
- A rerun that stored the whole new flow would claim a version its earlier nodes never ran.
- Before this, the commands found runs by flow name. One-pass and two-pass runs of `detect` and `scan` (decision 0031) counted as the same.
