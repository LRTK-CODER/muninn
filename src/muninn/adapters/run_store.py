import fcntl
import json
import os
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from muninn.core.errors import (
    ProjectExistsError,
    ProjectNotFoundError,
    RunInProgressError,
    RunNotFoundError,
)
from muninn.core.models import (
    Billing,
    JsonObject,
    NodeRun,
    NodeStatus,
    Project,
    Run,
    RunStatus,
    validate_identifier,
)

NODE_RUNS_COLUMNS = """(
    run_id TEXT NOT NULL REFERENCES runs(id), node_id TEXT NOT NULL, position INTEGER NOT NULL,
    kind TEXT NOT NULL, status TEXT NOT NULL, started_at TEXT, ended_at TEXT,
    model TEXT, billing TEXT, input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0, cost_usd REAL,
    tool_calls INTEGER NOT NULL DEFAULT 0, error TEXT,
    PRIMARY KEY (run_id, node_id))"""

SCHEMA = (
    """
CREATE TABLE IF NOT EXISTS projects (
    name TEXT PRIMARY KEY, source TEXT NOT NULL, source_snapshot TEXT NOT NULL,
    created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(name),
    flow_name TEXT NOT NULL, flow_sha256 TEXT NOT NULL, source_snapshot TEXT NOT NULL,
    note TEXT, status TEXT NOT NULL, stop_reason TEXT, started_at TEXT NOT NULL, ended_at TEXT);
CREATE TABLE IF NOT EXISTS node_runs """
    + NODE_RUNS_COLUMNS
    + ";"
)

MAKE_COST_NULLABLE = (
    "BEGIN IMMEDIATE; DROP TABLE IF EXISTS node_runs_new; CREATE TABLE node_runs_new "
    + NODE_RUNS_COLUMNS
    + """;
INSERT INTO node_runs_new
SELECT run_id, node_id, position, kind, status, started_at, ended_at, model, billing,
       input_tokens, output_tokens,
       CASE WHEN input_tokens + output_tokens > 0 AND cost_usd = 0 THEN NULL ELSE cost_usd END,
       tool_calls, error
FROM node_runs;
DROP TABLE node_runs;
ALTER TABLE node_runs_new RENAME TO node_runs;
COMMIT;
"""
)

LOCK_FILE = "run.lock"


def _text(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(UTC).isoformat()


def _time(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


class LocalRunStore:
    def __init__(self, home: Path) -> None:
        self._home = home
        home.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            _make_cost_nullable(conn)

    def project_dir(self, name: str) -> Path:
        return self._home / "projects" / validate_identifier(name, "project name")

    def source_dir(self, project: str) -> Path:
        return self.project_dir(project) / "source"

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self._home / "muninn.db")) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            with conn:
                yield conn

    def add_project(self, project: Project) -> None:
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO projects VALUES (?, ?, ?, ?)",
                    (
                        project.name,
                        project.source,
                        project.source_snapshot,
                        _text(project.created_at),
                    ),
                )
        except sqlite3.IntegrityError as error:
            raise ProjectExistsError(f"project {project.name!r} already exists") from error

    def get_project(self, name: str) -> Project:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM projects WHERE name = ?", (name,)).fetchone()
        if row is None:
            raise ProjectNotFoundError(f"project {name!r} does not exist")
        return _project(row)

    def list_projects(self) -> list[Project]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM projects ORDER BY name").fetchall()
        return [_project(row) for row in rows]

    def save_run(self, run: Run) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    note = excluded.note, status = excluded.status,
                    stop_reason = excluded.stop_reason, ended_at = excluded.ended_at
                """,
                (
                    run.id,
                    run.project,
                    run.flow_name,
                    run.flow_sha256,
                    run.source_snapshot,
                    run.note,
                    run.status,
                    run.stop_reason,
                    _text(run.started_at),
                    _text(run.ended_at),
                ),
            )

    def hold_run(self, run: Run) -> AbstractContextManager[None]:
        return self._lock_run(run, fcntl.LOCK_EX)

    def read_run(self, run: Run) -> AbstractContextManager[None]:
        return self._lock_run(run, fcntl.LOCK_SH)

    @contextmanager
    def _lock_run(self, run: Run, mode: int) -> Iterator[None]:
        directory = self._run_dir(run)
        directory.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(directory / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RunInProgressError(
                    f"run {run.id} is in progress in another process"
                ) from None
            yield
        finally:
            os.close(descriptor)

    def is_run_held(self, run: Run) -> bool:
        try:
            descriptor = os.open(self._run_dir(run) / LOCK_FILE, os.O_RDONLY)
        except FileNotFoundError:
            return False
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(descriptor)
        return False

    def get_run(self, run_id: str) -> Run:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise RunNotFoundError(f"run {run_id!r} does not exist")
        return _run(row)

    def list_runs(self, project: str | None = None) -> list[Run]:
        query = "SELECT * FROM runs"
        params: tuple[str, ...] = ()
        if project is not None:
            query += " WHERE project = ?"
            params = (project,)
        with self._connect() as conn:
            rows = conn.execute(query + " ORDER BY started_at, id", params).fetchall()
        return [_run(row) for row in rows]

    def save_node_run(self, node_run: NodeRun) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO node_runs VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    node_run.run_id,
                    node_run.node_id,
                    node_run.position,
                    node_run.kind,
                    node_run.status,
                    _text(node_run.started_at),
                    _text(node_run.ended_at),
                    node_run.model,
                    node_run.billing,
                    node_run.input_tokens,
                    node_run.output_tokens,
                    node_run.cost_usd,
                    node_run.tool_calls,
                    node_run.error,
                ),
            )

    def list_node_runs(self, run_id: str) -> list[NodeRun]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM node_runs WHERE run_id = ? ORDER BY position", (run_id,)
            ).fetchall()
        return [_node_run(row) for row in rows]

    def write_node_result(self, run_id: str, node_id: str, result: Mapping[str, object]) -> None:
        self._write_node_json(run_id, node_id, "result.json", result)

    def read_node_result(self, run_id: str, node_id: str) -> JsonObject | None:
        path = self._node_path(run_id, node_id) / "result.json"
        if not path.exists():
            return None
        loaded: JsonObject = json.loads(path.read_text(encoding="utf-8"))
        return loaded

    def write_node_issues(
        self, run_id: str, node_id: str, issues: Sequence[Mapping[str, object]]
    ) -> None:
        self._write_node_json(run_id, node_id, "issues.json", issues)

    def read_node_issues(self, run_id: str, node_id: str) -> list[JsonObject]:
        path = self._node_path(run_id, node_id) / "issues.json"
        if not path.exists():
            return []
        loaded: list[JsonObject] = json.loads(path.read_text(encoding="utf-8"))
        return loaded

    def write_node_exec(self, run_id: str, node_id: str, execution: Mapping[str, object]) -> None:
        self._write_node_json(run_id, node_id, "exec.json", execution)

    def read_node_exec(self, run_id: str, node_id: str) -> JsonObject | None:
        path = self._node_path(run_id, node_id) / "exec.json"
        if not path.exists():
            return None
        loaded: JsonObject = json.loads(path.read_text(encoding="utf-8"))
        return loaded

    def write_node_stderr(self, run_id: str, node_id: str, text: str) -> None:
        directory = self._node_path(run_id, node_id)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "stderr.log"
        temporary = path.with_suffix(".log.tmp")
        temporary.write_text(text, encoding="utf-8", newline="")
        temporary.replace(path)

    def read_node_stderr(self, run_id: str, node_id: str) -> str | None:
        path = self._node_path(run_id, node_id) / "stderr.log"
        return path.read_text(encoding="utf-8", newline="") if path.exists() else None

    def _write_node_json(self, run_id: str, node_id: str, name: str, data: object) -> None:
        directory = self._node_path(run_id, node_id)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / name
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
        temporary.replace(path)

    def append_message(self, run_id: str, node_id: str, message: Mapping[str, object]) -> None:
        directory = self._node_path(run_id, node_id)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "conversation.jsonl"
        _drop_partial_last_line(path)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(message) + "\n")

    def read_messages(self, run_id: str, node_id: str) -> list[JsonObject]:
        path = self._node_path(run_id, node_id) / "conversation.jsonl"
        if not path.exists():
            return []
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        if lines and not text.endswith("\n"):
            lines.pop()
        return [json.loads(line) for line in lines]

    def write_flow(self, run_id: str, text: str) -> None:
        directory = self._run_path(run_id)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "flow.json"
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(path)

    def read_flow(self, run_id: str) -> str:
        return (self._run_path(run_id) / "flow.json").read_text(encoding="utf-8")

    def reset_node(self, run_id: str, node_id: str) -> None:
        directory = self._node_path(run_id, node_id)
        for name in ("result.json", "issues.json", "conversation.jsonl", "exec.json", "stderr.log"):
            (directory / name).unlink(missing_ok=True)

    def _run_dir(self, run: Run) -> Path:
        return self.project_dir(run.project) / "runs" / run.id

    def _run_path(self, run_id: str) -> Path:
        return self._run_dir(self.get_run(run_id))

    def _node_path(self, run_id: str, node_id: str) -> Path:
        return self._run_path(run_id) / "nodes" / validate_identifier(node_id, "node id")


def _project(row: sqlite3.Row) -> Project:
    return Project(
        name=row["name"],
        source=row["source"],
        source_snapshot=row["source_snapshot"],
        created_at=datetime.fromisoformat(row["created_at"]),
    )


def _run(row: sqlite3.Row) -> Run:
    return Run(
        id=row["id"],
        project=row["project"],
        flow_name=row["flow_name"],
        flow_sha256=row["flow_sha256"],
        source_snapshot=row["source_snapshot"],
        note=row["note"],
        status=RunStatus(row["status"]),
        stop_reason=row["stop_reason"],
        started_at=datetime.fromisoformat(row["started_at"]),
        ended_at=_time(row["ended_at"]),
    )


def _node_run(row: sqlite3.Row) -> NodeRun:
    values: dict[str, Any] = dict(row)
    return NodeRun(
        **{
            **values,
            "status": NodeStatus(values["status"]),
            "billing": None if values["billing"] is None else Billing(values["billing"]),
            "started_at": _time(values["started_at"]),
            "ended_at": _time(values["ended_at"]),
        }
    )


def _make_cost_nullable(conn: sqlite3.Connection) -> None:
    columns = {row["name"]: row for row in conn.execute("PRAGMA table_info(node_runs)")}
    if columns["cost_usd"]["notnull"]:
        conn.executescript(MAKE_COST_NULLABLE)


def _drop_partial_last_line(path: Path) -> None:
    if not path.exists():
        return
    data = path.read_bytes()
    if data and not data.endswith(b"\n"):
        path.write_bytes(data[: data.rfind(b"\n") + 1])
