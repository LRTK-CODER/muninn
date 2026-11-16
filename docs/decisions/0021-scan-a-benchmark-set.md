# 0021. Scan a benchmark set with one command

- Status: accepted
- Date: 2026-11-17
- Issue: #70
- Decided by: Claude during an unattended run. The user delegated decisions not covered by the design draft or earlier decisions.

## Decision

`muninn bench scan [CASES...] --set dev|holdout --flow scan` scans every case of a set, or the cases named. For each case it fetches the pinned source as `muninn bench fetch` does and creates a project named after the case id if there is none. It then looks at the newest run of that project with the same flow name:

| Newest run | Action |
|---|---|
| none, or `--again` given | start a new run |
| succeeded | skip |
| stopped or failed | resume it |
| still running in another process | skip |

A run stopped by a usage limit is resumed every 20 minutes, at most 12 times. After that the command stops. Ctrl-C stops the command with exit code 130. A failed run is reported, and the command goes on to the next case. The output never shows a repository URL, and for the holdout set a failed fetch shows no git error text.

## Why

- It replaces a shell script that lived outside the repository, so another session can repeat the 41 RealVuln scans.
- Running the same command again continues where it stopped instead of paying for finished cases again.
- The holdout case ids are opaque, but repository URLs and git errors would show which app a case is.
