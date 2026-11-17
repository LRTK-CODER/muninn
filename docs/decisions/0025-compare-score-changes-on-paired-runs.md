# 0025. Compare score changes on three runs per app, paired with the baseline

- Status: accepted
- Date: 2026-11-17
- Issue: #66
- Decided by: Claude, inside the delegation of decision 0024. The owner approved the rule in the process design (section 5).

## Decision

A change to the `scan` flow is judged on the dev set with three runs per app. A change to one node is rerun from that node on the baseline runs (`muninn bench rerun`) and compared run by run with the baseline. The verdict is keep, revert, or unclear. Holdout is not used to pick changes. It runs only on a fixed candidate at the end of a major stage.

## Why

- The same code gave a set F3 of 0.63, 0.67, and 0.64 in three passes over the 9 dev apps. One app moved by 0.17 between its three runs. One run per app cannot show a change of 0.04.
- With three runs per app and paired reruns, a prompt change of +0.04 F3 stood out from the noise. 18 of 27 pairs rose, and the 95% interval over apps was +0.007 to +0.069.
- Picking changes by the holdout score would turn holdout into a tuning set, against the design draft (5.7).
