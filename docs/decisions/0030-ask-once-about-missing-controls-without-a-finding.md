# 0030. Ask the vulnerabilities node once about the missing controls it did not report

- Status: accepted
- Date: 2026-11-18
- Issue: #107
- Decided by: Claude, inside the delegation of decision 0024 (how a feature is built). It changes section 4.6 of the design of decision 0028, which said that a `missing` cell without a finding is not followed up.

## Decision

After the `vulnerabilities` node gives its result, muninn lists the `missing` cells of the controls table that have no finding near them and asks the node once to look at those lines again. The findings the node adds are appended to its result. A cell counts as reported when a finding in the same file, within 3 lines, has a CWE of that control. There is one such question per node run, and its answer is not sent back for review.

Until the dev comparison has a verdict, the node runs in a separate bundled flow, `detect-controls`. The `scan` and `detect` flows keep their nodes and prompts.

## Why

- On two dev apps, one run each, the node with the table alone scored F3 0.68 and 0.66. The three baseline runs of those apps scored 0.55 to 0.76 and 0.60 to 0.70. The node had dropped true leads of the table: 5 of the 17 that reach an answer on the first app.
- With the second look, the same two runs ended at F3 0.76 and 0.73. Each gained 3 answers, and 3 of those 6 were never found by the baseline. Each also added 10 false findings, and precision fell from 73% to 56% on both.
- One question bounds the cost to one more model call per run.
