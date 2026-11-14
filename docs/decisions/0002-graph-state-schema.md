# 0002. JSON-only TypedDict graph state, Pydantic at node boundaries

- Status: accepted
- Date: 2026-11-14
- Issue: #1

## Decision

Define LangGraph graph state as a TypedDict that holds only JSON values. Validate LLM and tool output with Pydantic models at each node boundary before it enters state. On resume, validate each saved node result against the current models. Reuse the nodes that pass, and rerun from the first node that fails.

## Why

- A stopped run must still resume after muninn's code changes, because rerunning finished nodes costs money again. Pydantic objects in checkpoints break or load silently as dicts after a class moves or gains a required field.
- With Pydantic, Dataclass, or Enum values in state, the checkpointer warns that deserializing an unregistered type will be blocked in a future version. A state with primitives only gave no warning.
- A Pydantic state schema validates only each node's input, so the last node's output is never checked.
