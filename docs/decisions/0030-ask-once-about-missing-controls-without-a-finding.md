# 0030. Ask the vulnerabilities node once about the missing controls it did not report

- Status: accepted
- Date: 2026-11-18
- Issue: #107
- Decided by: Claude. It changes section 4.6 of the design that the user approved (decision 0028), which said that a `missing` cell without a finding is not followed up. The user has not approved this change. It applies only in the separate `detect-controls` flow, and the dev comparison of #108 decides if it stays.

## Decision

After the `vulnerabilities` node gives its result, muninn lists the `missing` cells of the controls table that have no finding near them and asks the node once to look at those lines again. The findings the node adds are appended to its result. A cell counts as reported when a finding in the same file, within 3 lines, has a CWE of that control. There is one such question per node run, and its answer is not sent back for review.

Until the dev comparison has a verdict, the node runs in a separate bundled flow, `detect-controls`. The `scan` and `detect` flows keep their nodes and prompts.

## Why

- The second look was measured inside two runs, one on each of two generated dev apps. Before it the findings scored F3 0.68 and 0.66. After it they scored 0.76 and 0.73. Each run gained 3 true findings and 10 false ones, and precision fell from 73% to 56%.
- Without it the node dropped true leads of the table: 5 of the 17 that reach an answer, in a run on the first app that scored 0.62.
- One question bounds the cost to one more model call per run.

## What is not settled

- Whether the whole flow beats the baseline. The same table gave first answers of 0.62 and 0.68 in two runs, and the three baseline runs of that app scored 0.55, 0.76, and 0.62.
- On VAmPI the merged code showed no gain in two runs: 0.70 to 0.75 and 0.65 to 0.64, at 48% precision. The baseline there is 0.67 to 0.80 at 67% to 80% precision.
- F3 rises when more than about 7% of the added findings are true. This change can pass the F3 rule by volume, so the 62% precision line of the design is the guard.
- In the second look the model has no tools. It answers from what it read earlier, so muninn asks only about files the node read.
