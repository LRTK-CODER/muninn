# 0032. Keep the controls table out of the default flows

- Status: superseded by 0033
- Date: 2026-11-19
- Issue: #108, #103
- Decided by: Claude, under the rule for unattended progress: a limit the user set is kept without asking. The user had not chosen among the three options of #108, and said on 2026-11-18 that the table alone looked better than the table with the second look. The user can overrule this.

## Decision

The `controls` node stays in the measurement flow `detect-controls`. The `detect` and `scan` flows do not get it. The result `endpoint-controls/1` and its checks stay, because #83 uses them. The second look of 0030 stays only in `detect-controls`.

## Why

- The table alone is unclear by the rule of the design: a paired F3 gain of +0.0298, under the +0.03 it asks for, at 61.2% precision.
- The table with the second look gains +0.063 at 50.5% precision. The design asks the user under 62%, and the rule for unattended progress keeps that line without asking.
- Two merged passes without the table gain +0.039 to +0.046 at 62.0% to 64.1% precision (0031). The table with two merged passes reaches 79.8% recall at 54.0% precision, measured on 2026-11-19. That option stays open to the user.
