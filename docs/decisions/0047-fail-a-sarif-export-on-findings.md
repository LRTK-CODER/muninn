# 0047. Let `run export` end as a failure when the run has findings

- Status: accepted
- Date: 2026-11-22
- Issue: #81
- Decided by: Claude. The user said on 2026-11-22 to go on with the next work in the automatic order, with a spending cap of 0 dollars. Claude chose #81 because it is the only roadmap item that needs no model run. The user approved the minimum version in the process design (section 2.2). The user has not read this text.

## Decision

`muninn run export <run> --format sarif` takes `--fail-on findings` or `--fail-on all`. It writes the SARIF log first and then exits with code 3 when the run has an entry in the Findings list (`findings`), or in either list (`all`). Without the option nothing changes. There is no gate by CVSS rating, and `run start` does not take the option.

The design is in `docs/superpowers/specs/2026-11-22-ci-gate-design.md`.

## Why

- The process design names this as the minimum version of CI use: export SARIF and end as a failure when there are findings.
- The two values follow the two lists of 0040. Which one a CI job uses is the choice of the person who sets it up, so there is no default.
- Code 3 is free: 1 is an error, 2 a bad option and 130 a stopped run. A CI job can tell "muninn broke" from "muninn found something".
- A CVSS rating exists only when a flow has the `report` node, and muninn checks only the form of a vector.
