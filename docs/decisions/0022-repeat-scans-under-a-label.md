# 0022. Repeat scans under a label and score them with mean and spread

- Status: accepted
- Date: 2026-11-17
- Issue: #66
- Decided by: Claude during an unattended run. The user delegated decisions not covered by the design draft or earlier decisions.

## Decision

A label is a run's `note`. `muninn bench scan --label TEXT --runs N` starts runs with that note and counts only runs of the same flow and the same note. It converges to N succeeded runs per case: a stopped or failed labeled run is resumed first, then new runs start until N runs have succeeded, so running the command again does nothing more. Cases go round-robin, so every case has one run before any case gets a second. A case whose run failed or is held elsewhere is left out of later passes. `--runs` needs `--label` and cannot be combined with `--again`. Without `--label`, `bench scan` is unchanged (0021).

`muninn bench run --label TEXT` scores every finished run with that note and prints, per vulnerability case, the number of runs and the mean and min..max of recall, precision and F3. It adds the set total per pass, where pass i is the i-th run of every case. Each pass is added up as the existing totals are, before the ratios are taken. The authentication table does not support `--label`. `muninn run rerun --label TEXT` sets the new run's note to the label, so a prompt A/B made with `rerun` can be repeated under a label too.

## Why

- Every score so far is one run per app, so a change cannot be told from run-to-run noise (#66). Mean and spread over the same label give the lever for each later before/after comparison.
- The note already exists on a run, so no database column or new concept is added.
- Counting succeeded runs per label makes the command safe to repeat after a usage limit or a crash without paying for finished runs again.
