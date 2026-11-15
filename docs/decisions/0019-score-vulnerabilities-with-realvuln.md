# 0019. Score vulnerabilities with RealVuln instead of OWASP Benchmark

- Status: accepted
- Date: 2026-11-16
- Issue: #56
- Decided by: the user on 2026-11-16

## Decision

muninn scores vulnerabilities other than authentication against RealVuln. The VAmPI answers come first, then the Python apps that RealVuln generated in 2026. This replaces item 4 of 0018 and its three conditions on OWASP Benchmark. The rest of 0018 stands.

## Why

- The user wants the sample to run whole, as one app. A sample of several hundred OWASP Benchmark cases does not fit in one run of the current nodes. A RealVuln app is read whole in one run.
- RealVuln has answers for VAmPI, which the dev set already scans.
- RealVuln marks safe code that looks suspicious, so false positives can be counted, and its answers give file, line, and CWE, so code can score them.
- The candidates and what was not verified are in Issue #56.
