# 0026. Report each finding in the scan flow and export SARIF

- Status: accepted
- Date: 2026-11-17
- Issue: #79
- Decided by: the user on 2026-11-17 (the two uses, SARIF, both CVSS versions, no label about dynamic verification, a separate report node). Claude decided the rest inside the delegation of decision 0024: the `detect` flow, the title echo, and the export rules.

## Decision

The last node of the `scan` flow writes one report per finding: a CVSS 3.1 and a CVSS 4.0 base vector with the reason for them, the impact, how to reproduce the finding, and how to fix it. The result is `finding-reports/1`, which extends the run record of 0006. muninn computes both CVSS scores from the vectors, and the model does not write scores. `muninn run export <run> --format sarif` builds a SARIF 2.1.0 file from the findings and their reports without calling a model. Benchmark scans use a new `detect` flow that ends before the report node. The design is in `docs/superpowers/specs/2026-11-17-report-stage-design.md`.

## Why

- The report serves a developer who fixes the finding and a bug bounty submission. SARIF is a standard format that can be converted to other forms later.
- A separate node leaves the `vulnerabilities` node, which the benchmark scores, unchanged.
- With `detect`, a failed report node cannot drop a benchmark run, and benchmark scans do not pay for reports.
