# 0003. Repository layout

- Status: accepted
- Date: 2026-11-14
- Issue: #4

## Decision

```
src/
├── muninn/          Python package
│   ├── core/        domain models (Flow, Node, Run, Finding) and ports
│   ├── adapters/    LLM (Claude, OpenAI, Codex), tool execution (Docker), run record storage
│   ├── cli/         CLI
│   └── api/         web API that the frontend calls
└── frontend/        web UI (JavaScript)
benchmarks/
├── scoring/         scoring code, readable by development agents
├── dev/             development set answers, blocked for development agents
└── holdout/         final check set answers, blocked for development agents
tests/               tests, plus the answer format and a fake sample
```

## Why

- All sources live under `src/`. The Python package uses the standard src layout, so imports read `muninn.core` instead of a generic `core`.
- `cli/` and `api/` are both entry points into muninn, so they sit side by side. Revisit when the web server must deploy separately.
- Scoring code changes with the run record format, so agents must be able to read, test, and review it. Only the answers are blocked.
