# 0007. Flow definition: one YAML file with an ordered node list

- Status: accepted
- Date: 2026-11-15
- Issue: #15
- Decided by: Claude, delegated by the user on 2026-11-14

## Decision

A flow is one YAML file. muninn loads it into a Pydantic model that rejects unknown keys. Nodes run in list order, and each node receives the results of all earlier nodes. The first flow runs on VAmPI with agent nodes only:

```yaml
name: agent-auth
model: codex:gpt-5.6-sol
nodes:
  - id: endpoints
    kind: agent
    prompt: prompts/endpoints.md
    tools: [list_files, read_file, grep]
    output: endpoints
  - id: auth
    kind: agent
    prompt: prompts/auth.md
    tools: [read_file, grep]
    output: endpoint-auth
  - id: report
    kind: agent
    prompt: prompts/report.md
    output: report
```

| Key | Applies to | Meaning |
|---|---|---|
| `name` | flow | Flow name, stored in `runs.flow_name` |
| `model` | flow, agent node | `provider:model`, where the provider is `anthropic`, `openai`, or `codex`. A node value overrides the flow value. |
| `nodes` | flow | Ordered list. The order is the only edge. |
| `id` | node | Matches `[a-z][a-z0-9-]*` and is unique in the flow. It names the node folder in the run record (0006). |
| `kind` | node | `agent` or `tool` |
| `prompt` | agent node | Markdown file, relative to the flow file |
| `tools` | agent node | Built-in agent tools: `list_files`, `read_file`, `grep` |
| `output` | agent node | Name of a result schema in muninn: `endpoints`, `endpoint-auth`, or `report` |
| `tool` | tool node | Name of a tool definition (0008) |

At run start, muninn reads the prompt files and tool definitions into the core `Flow` model and writes that model to `flow.json` in the run folder. `muninn run start --flow` takes a file path or the name of a flow bundled with muninn.

Not covered here: branches and explicit edges, choosing which earlier results a node receives, output schemas written in the flow file, and a budget key. `--budget` stays a CLI option. Each later addition is a new optional key, so existing flow files stay valid.

## Why

- The design draft (5.1) defines a flow as nodes in a chain, where each earlier result feeds the next node. A list order says that with no edge syntax.
- The same flow in YAML and in TOML parsed to an equal Pydantic model (measured). YAML took 18 lines and TOML took 23. The design draft (5.2) already writes definitions in YAML.
- YAML 1.1 reads an unquoted `off` as `false` (measured). A misspelled key, a wrong `kind`, and a `false` in a string field each failed at load with the field path (measured), so a bad file stops before any LLM call.
- A named output schema gives the benchmark a known result shape and keeps LangGraph state as JSON (0002).
- The default model follows the Codex subscription rule in the design draft (3). `gpt-5.6-sol` is OML's default Codex model.
