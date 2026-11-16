# 0020. Rerun a run from one node as a new run

- Status: accepted
- Date: 2026-11-17
- Issue: #68
- Decided by: Claude during an unattended run. The user delegated decisions not covered by the design draft or earlier decisions.

## Decision

`muninn run rerun <run> --from <node>` makes a new run. It uses the current flow of the same name, or the one `--flow` names. The nodes before `<node>` must match the old run's nodes by id and position and have a valid result. Their records, results, issues, and conversations are copied unchanged into the new run. The new run then runs from `<node>` to the end. Its `note` is `rerun of <run> from <node>`. The old run does not change.

This fills the gap 0006 left open: a rerun links to the run it came from through `note`.

## Why

- The old and the new run stay side by side, so `muninn bench run --run` can score both and compare a prompt change.
- The copied nodes keep their cost and token counts, so the cost of a rerun is the cost of the whole flow that produced its results. What the rerun itself spent is the cost of the nodes from `<node>` on.
- The new run's LangGraph checkpoint starts as if the copied nodes had run, so `muninn run resume` works on it without changes. No database column was added.
