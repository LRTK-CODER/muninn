# 0006. Run record: SQLite rows plus per-node files

- Status: accepted
- Date: 2026-11-15
- Issue: #14
- Decided by: Claude, delegated by the user on 2026-11-14

## Decision

A run record has two parts under `MUNINN_HOME` (default `~/.muninn`). `muninn.db` holds the rows that lists, progress views, and benchmark trends query. The run folder holds what a person or the benchmark reads in full. LangGraph's checkpoint tables live in the same `muninn.db`, and only resume reads them. The CLI, the web, and the benchmark read the rows and the files, never the checkpoints.

```
~/.muninn/
├── muninn.db
└── projects/vampi/runs/20261114-153012-7f3a/
    ├── flow.json                  resolved flow: prompts and tool definitions inlined
    └── nodes/
        ├── endpoints/
        │   ├── result.json
        │   └── conversation.jsonl
        ├── auth/
        │   ├── result.json
        │   └── conversation.jsonl
        └── report/
            ├── result.json
            └── conversation.jsonl
```

```sql
CREATE TABLE projects (name TEXT PRIMARY KEY, source TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE runs (
	id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(name),
	flow_name TEXT NOT NULL, flow_sha256 TEXT NOT NULL, source_snapshot TEXT NOT NULL,
	note TEXT, status TEXT NOT NULL, stop_reason TEXT, started_at TEXT NOT NULL, ended_at TEXT);
CREATE TABLE node_runs (
	run_id TEXT NOT NULL REFERENCES runs(id), node_id TEXT NOT NULL, position INTEGER NOT NULL,
	kind TEXT NOT NULL, status TEXT NOT NULL, started_at TEXT, ended_at TEXT,
	model TEXT, billing TEXT, input_tokens INTEGER NOT NULL DEFAULT 0,
	output_tokens INTEGER NOT NULL DEFAULT 0, cost_usd REAL NOT NULL DEFAULT 0,
	tool_calls INTEGER NOT NULL DEFAULT 0, error TEXT,
	PRIMARY KEY (run_id, node_id));
```

`result.json` is the node's Pydantic result dumped as JSON, with a `schema` key that names the model and its version. The benchmark scores the last node, in flow order, whose result has `"schema": "endpoint-auth/1"`:

```json
{
	"schema": "endpoint-auth/1",
	"endpoints": [
		{
			"method": "GET",
			"path": "/users/v1",
			"access": "public",
			"reason": "No token check on the route or in the handler.",
			"found_by": "agent",
			"evidence": [{"file": "api_views/users.py", "line": 10}]
		}
	]
}
```

`conversation.jsonl` holds one message per line. muninn appends each line as it happens. `role` is one of `system`, `muninn` (instructions and context that muninn writes), `user` (a person), `assistant`, or `tool`:

```json
{"role": "muninn", "content": "Results of earlier nodes: ...", "at": "2026-11-14T15:31:00Z"}
{"role": "assistant", "content": "", "thinking": "Check decorators.", "tool_calls": [{"id": "c1", "name": "grep", "args": {"pattern": "token_required"}}], "usage": {"input_tokens": 1200, "output_tokens": 80}, "at": "2026-11-14T15:31:04Z"}
{"role": "tool", "tool_call_id": "c1", "content": "api_views/users.py:42:@token_required", "at": "2026-11-14T15:31:04Z"}
```

Rules:

- A run ID is `YYYYMMDD-HHMMSS-xxxx` in UTC with four random hex digits. It is also the LangGraph `thread_id`.
- Only a person writes a `user` line. The benchmark counts a run as human-touched if any conversation in it has a `user` line.
- `found_by` is `agent`, or the ID of the endpoint-list node that reported the endpoint.
- Run totals are sums over `node_runs`. The `runs` table stores no totals.
- A call through the Codex subscription has `billing` = `subscription`, and `cost_usd` is the API list price. Other calls have `billing` = `api`.
- `source_snapshot` is `commit:<sha>` or `content-sha256:<hex>`. `flow_sha256` is the SHA-256 of `flow.json`.
- muninn writes `result.json` once, through a temporary file and a rename. Readers skip a partial last line in `conversation.jsonl`.
- A tool node folder holds `result.json` (`"schema": "tool-output/1"` and the tool's JSON under `output`), `exec.json` (argv, image, image ID, exit code, duration), and `stderr.log`.

Not covered here: where benchmark scores are stored, and how a rerun or a chat links to the run it came from.

## Why

- A LangGraph checkpoint is a msgpack blob (measured, `langgraph-checkpoint-sqlite` 3.1.3), so a reader without LangGraph cannot use it. Muninn's tables and LangGraph's `checkpoints` and `writes` tables worked in one SQLite file.
- LangChain serializes muninn's prompt and a person's chat message to the same `"type": "human"` (measured). A separate `muninn` role lets the benchmark detect human intervention with one key check.
- Pydantic dumps and validates the result files. OML wrote and read its result files by hand in `result_files.py`, which grew to 4587 lines.
