# 0018. Build the minimum features needed to find vulnerabilities next

- Status: accepted
- Date: 2026-11-16
- Issue: #49
- Decided by: the user on 2026-11-16

## Decision

The next work is the minimum set of features that gets muninn to finding vulnerabilities:

1. A node that finds vulnerabilities. It takes the endpoints, parameters, and authentication results from the earlier nodes.
2. A result format for a vulnerability: where it is, what it is, and why.
3. A way to view the results: `muninn run show`.
4. Importing OWASP Benchmark and scoring against it.

"Minimum" limits the tool's features. It does not limit the kinds of vulnerabilities muninn looks for.

OWASP Benchmark is used under three conditions. Its answers are removed from the source before a scan. Only 100 to 200 cases per kind are run. It is used only as a dev set, because its cases are artificial.

Deferred: the web UI, tool nodes (Docker), CI and SARIF, a cost cap, automatic provider switching, suggested fixes, OpenAPI export, and a verification step that tries to disprove findings.

## Why

- The goal is to reach finding vulnerabilities with as few features as possible.
- The current benchmarks have answers only for authentication and authorization, so other kinds of vulnerabilities cannot be scored. Running OWASP Benchmark alongside lets muninn score them.
