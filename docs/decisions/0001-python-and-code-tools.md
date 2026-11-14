# 0001. Python 3.13, uv, ruff, mypy --strict, import-linter

- Status: accepted
- Date: 2026-11-14
- Issue: #1

## Decision

Use Python 3.13, uv for project and dependency management, ruff for lint and format, mypy `--strict` on the whole codebase, and import-linter for layer rules. A module without type information is excluded from mypy one module at a time.

## Why

- LangGraph compatibility matters most. Python 3.13 is the newest version in langgraph's classifiers, and the LangGraph and LangChain stack imports with no warnings under `-W error`. On 3.14 the same import fails on a `langsmith` deprecation warning.
- mypy `--strict` gave 0 errors on a typed LangGraph app and caught 4 of 4 planted bugs. ty gave false positives on `StateGraph(State)`. pyright in strict mode reported unknown-type errors on LangGraph calls.
- import-linter can ban LangChain SDK imports from inner layers. tach could not ban them per layer.
