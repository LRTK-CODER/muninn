# 0027. Compute CVSS scores with the cvss package

- Status: accepted
- Date: 2026-11-17
- Issue: #92
- Decided by: Claude on 2026-11-17, inside the delegation of decision 0024. Section 7 of the report stage design leaves this choice to the builder.

## Decision

muninn computes CVSS 3.1 and 4.0 base scores with the Red Hat `cvss` package (3.6, LGPLv3+), a new runtime dependency. muninn checks the vector against its own table of base metrics before it calls the package.

## Why

- CVSS 4.0 scoring needs a lookup table of 270 entries and an interpolation step. Own code for it is more likely to be wrong than the package.
- The package also accepts `CVSS:3.0` vectors and threat and environmental metrics. The report stage allows only the base metrics of 3.1 and 4.0, so the check stays in muninn.
- The package gives the scores that the FIRST example documents state for the 35 example vectors in the tests.
