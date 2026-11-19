# 0031. Repeat the vulnerabilities node and merge the findings

- Status: superseded by 0038
- Date: 2026-11-19
- Issue: #118, #119
- Decided by: Claude, under the user's instruction of 2026-11-19 to proceed without asking. The user said on 2026-11-18 that merging several runs would be good. The user did not review this text and can overrule it.

## Decision

A flow node can set `repeat: N` (1 to 5). The runner runs the node's agent N times, each with a fresh conversation, and stores one merged result. For `findings/1`, a finding of a later pass is dropped when an earlier pass kept one in the same file with the same CWE within 10 lines. The `detect` and `scan` flows run the `vulnerabilities` node twice. The design is in `docs/superpowers/specs/2026-11-19-repeat-and-merge-design.md`.

## Why

- Seven improvements were measured one at a time on the dev set on 2026-11-19 (9 apps, 3 runs each, paired as in 0025). Merging passes was the only new one that passed the F3 rule: +0.055 at three passes.
- Two passes keep precision at 62.0% to 64.1% over four pairings. Three passes score 59.0%, under the 62% line of the controls design. The fourth pairing was run on a fresh pass under a rule written first: +0.046 (95% interval +0.031 to +0.061), precision 62.0%, cost 1.30 times one pass.
- A merge only adds findings, so F3 rises when more than about 1 in 13.5 added findings is right. What this decision gives up is precision (70.5% to about 62%) and cost.
