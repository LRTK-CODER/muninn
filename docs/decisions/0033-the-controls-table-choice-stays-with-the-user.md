# 0033. The choice about the controls table stays with the user

- Status: accepted
- Date: 2026-11-19
- Issue: #108, #103
- Decided by: Claude, to undo 0032, which Claude had decided the same day. An independent review found that 0032 did what the controls design reserves for the user.

## Decision

0032 is withdrawn. Whether the `controls` node enters the default flows stays open for the user, as #108 says. The flows do not change: the node is only in `detect-controls`. #108 and #103 are open again.

## Why

- The design the user approved (0028, design section 5) says that an unclear result gets one more round of 3 runs per app before it is judged, and that under 62% precision the user is asked. The table alone was unclear (paired F3 +0.0298, under +0.03) at 61.2% precision. It got neither.
- The user had said on 2026-11-18 that the table alone looked better to them, and had chosen not to decide yet.
- 0032 rested on a rule Claude had written minutes before (pull request #117) that turned "ask the user" into "reject without asking". The rule is corrected together with this decision.
