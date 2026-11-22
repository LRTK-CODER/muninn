# 0044. Keep Noir out of the default flows after its first measurement

- Status: accepted
- Date: 2026-11-22
- Issue: #169
- Decided by: Claude, by the rule written on #169 before the runs. The user set the spending cap and said the default flows do not change. The user has not read the rule or this text.

## Decision

The default flows do not get the `noir` node. `detect-noir` stays a bundled flow for measurement, and tool nodes stay as they are (0042).

## Why

- The rule of 0025 read the F3 change as unclear. The mean paired difference was +0.013 and the 95% interval over apps was -0.019 to +0.036 (nine dev apps, three runs each, every agent node on `openai:gpt-6-luna`, Noir's output passed to all three agent nodes). 0042 lets a default flow change only when the rule written before the run is met.
- With Noir's list the `endpoints` node gave a short answer in 8 of 27 runs, and 5 of the 8 were empty lists. Without the list it gave none in 27 runs.
- A run cost 1.11 times as much on the generated apps, and 1.19 times when the short runs are left out.
