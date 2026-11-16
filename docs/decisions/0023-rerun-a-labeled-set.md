# 0023. Rerun a labeled set of scans from one node

- Status: accepted
- Date: 2026-11-17
- Issue: #66
- Decided by: Claude during an unattended run. The user delegated decisions not covered by the design draft or earlier decisions.

## Decision

`muninn bench rerun [CASES...] --set dev|holdout --label BASE --from NODE --as NEW [--flow scan]` makes one rerun (0020) of every succeeded run labeled BASE (0022), using the flow `--flow` names, and labels the new runs NEW. It does not fetch: a case with no project, or with no succeeded run labeled BASE, is noted and skipped, and does not make the exit code nonzero. `--as` must differ from `--label`. `--from` must be a node of the flow, checked before any run starts.

Per case, the BASE runs are taken oldest first and the i-th succeeded NEW run is the partner of the i-th BASE run. The command converges to a partner for every BASE run. It acts on the newest NEW run first: a stopped or failed one is resumed, with the same usage-limit wait loop as `bench scan` (20 minutes, at most 12 times). Then each BASE run without a partner is rerun with `Engine.rerun(source, flow, node, note=NEW)`. Running the command again does nothing once every BASE run has a partner. Cases go round-robin by pass, as in `bench scan`. The case table shows `rerun` as the action and `done/wanted` runs per case.

`muninn bench run --label NEW` then scores the NEW runs, and `--label BASE` scores the runs they came from, with mean and spread (0022).

The command shares the action table, the result values, the wait loop, and the summary table with `bench scan`. The scan loop takes the rerun as another way to start a run.

## Why

- A prompt candidate for one node is tested against the same runs that produced the baseline, so the nodes before `<node>` are identical and only the changed node differs between the two labels.
- Running again after a stop or a usage limit continues where it stopped and does not pay for finished reruns again.
- Pairing by order needs no new field on a run. The note stays the only link, as in 0020 and 0022.
