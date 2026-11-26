import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from muninn.adapters.paths import muninn_home
from muninn.adapters.run_store import LocalRunStore
from muninn.core.errors import (
    InvalidIdentifierError,
    ProjectChangedError,
    ProjectExistsError,
    ProjectNotFoundError,
    RunInProgressError,
    RunNotFoundError,
)
from muninn.core.models import (
    Billing,
    NodeRun,
    NodeStatus,
    Project,
    Run,
    RunStatus,
    SubagentRun,
    SubagentStatus,
)

T0 = datetime(2026, 11, 14, 15, 30, 12, tzinfo=UTC)
T1 = datetime(2026, 11, 14, 15, 31, 0, tzinfo=UTC)
RUN_ID = "20261114-153012-7f3a"


@pytest.fixture
def store(muninn_home: Path) -> LocalRunStore:
    return LocalRunStore(muninn_home)


def project(name: str = "demo") -> Project:
    return Project(name=name, source="/src", source_snapshot="content-sha256:ab", created_at=T0)


def run(status: RunStatus = RunStatus.RUNNING, **fields: object) -> Run:
    base: dict[str, object] = {
        "id": RUN_ID,
        "project": "demo",
        "flow_name": "simple",
        "flow_sha256": "f" * 64,
        "source_snapshot": "content-sha256:ab",
        "status": status,
        "started_at": T0,
    }
    return Run(**{**base, **fields})  # type: ignore[arg-type]


def node(node_id: str, position: int, **fields: object) -> NodeRun:
    base: dict[str, object] = {
        "run_id": RUN_ID,
        "node_id": node_id,
        "position": position,
        "kind": "agent",
        "status": NodeStatus.PENDING,
    }
    return NodeRun(**{**base, **fields})  # type: ignore[arg-type]


@pytest.fixture
def started(store: LocalRunStore) -> LocalRunStore:
    store.add_project(project())
    store.save_run(run())
    return store


def test_muninn_home_defaults_to_dot_muninn_and_honors_the_variable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("MUNINN_HOME", str(tmp_path / "x"))
    assert muninn_home() == tmp_path / "x"

    monkeypatch.delenv("MUNINN_HOME")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert muninn_home() == tmp_path / ".muninn"


def test_projects_round_trip_sorted_by_name(store: LocalRunStore) -> None:
    store.add_project(project("zeta"))
    store.add_project(project("alpha"))

    assert [p.name for p in store.list_projects()] == ["alpha", "zeta"]
    assert store.get_project("alpha") == project("alpha")


def test_adding_a_project_twice_fails(store: LocalRunStore) -> None:
    store.add_project(project())

    with pytest.raises(ProjectExistsError):
        store.add_project(project())


def test_unknown_project_and_run_raise_not_found(store: LocalRunStore) -> None:
    with pytest.raises(ProjectNotFoundError):
        store.get_project("nope")
    with pytest.raises(RunNotFoundError):
        store.get_run(RUN_ID)


def test_a_run_needs_an_existing_project(store: LocalRunStore) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        store.save_run(run())


def test_saving_a_run_again_updates_status_and_end_time(started: LocalRunStore) -> None:
    started.save_run(run(RunStatus.FAILED, stop_reason="budget", ended_at=T1))

    saved = started.get_run(RUN_ID)
    assert (saved.status, saved.stop_reason, saved.ended_at) == (RunStatus.FAILED, "budget", T1)
    assert saved.started_at == T0
    assert started.list_runs("demo") == [saved]
    assert started.list_runs("other") == []


def test_node_runs_keep_tokens_cost_and_timing_and_list_in_flow_order(
    started: LocalRunStore,
) -> None:
    started.save_node_run(node("report", 1))
    started.save_node_run(
        node(
            "endpoints",
            0,
            status=NodeStatus.SUCCEEDED,
            started_at=T0,
            ended_at=T1,
            model="gpt-5",
            billing=Billing.SUBSCRIPTION,
            input_tokens=1200,
            output_tokens=80,
            cost_usd=0.0123,
            tool_calls=3,
        )
    )

    first, second = started.list_node_runs(RUN_ID)
    assert (first.node_id, second.node_id) == ("endpoints", "report")
    assert (first.input_tokens, first.output_tokens, first.cost_usd) == (1200, 80, 0.0123)
    assert (first.billing, first.started_at, first.ended_at) == (Billing.SUBSCRIPTION, T0, T1)
    assert second.billing is None


def test_saving_a_node_run_again_replaces_it(started: LocalRunStore) -> None:
    started.save_node_run(node("auth", 0, status=NodeStatus.RUNNING))
    started.save_node_run(node("auth", 0, status=NodeStatus.FAILED, error="boom"))

    [saved] = started.list_node_runs(RUN_ID)
    assert (saved.status, saved.error) == (NodeStatus.FAILED, "boom")


def test_node_result_is_written_as_json_without_leftover_temp_files(
    started: LocalRunStore, muninn_home: Path
) -> None:
    result = {"schema": "endpoint-auth/1", "endpoints": []}

    assert started.read_node_result(RUN_ID, "auth") is None
    started.write_node_result(RUN_ID, "auth", result)

    folder = muninn_home / "projects" / "demo" / "runs" / RUN_ID / "nodes" / "auth"
    assert json.loads((folder / "result.json").read_text()) == result
    assert [p.name for p in folder.iterdir()] == ["result.json"]
    assert started.read_node_result(RUN_ID, "auth") == result


def test_rewriting_a_node_result_replaces_it(started: LocalRunStore) -> None:
    started.write_node_result(RUN_ID, "auth", {"schema": "a/1", "n": 1})
    started.write_node_result(RUN_ID, "auth", {"schema": "a/1", "n": 2})

    assert started.read_node_result(RUN_ID, "auth") == {"schema": "a/1", "n": 2}


def test_messages_append_one_per_line_and_read_back_in_order(
    started: LocalRunStore, muninn_home: Path
) -> None:
    started.append_message(RUN_ID, "auth", {"role": "muninn", "content": "context"})
    started.append_message(RUN_ID, "auth", {"role": "assistant", "content": "한글"})

    assert [m["role"] for m in started.read_messages(RUN_ID, "auth")] == ["muninn", "assistant"]
    path = muninn_home / "projects" / "demo" / "runs" / RUN_ID / "nodes" / "auth"
    assert len((path / "conversation.jsonl").read_text().splitlines()) == 2


def test_reading_messages_skips_a_partial_last_line(
    started: LocalRunStore, muninn_home: Path
) -> None:
    started.append_message(RUN_ID, "auth", {"role": "muninn", "content": "ok"})
    path = muninn_home / "projects" / "demo" / "runs" / RUN_ID / "nodes" / "auth"
    with (path / "conversation.jsonl").open("a") as handle:
        handle.write('{"role": "assist')

    assert started.read_messages(RUN_ID, "auth") == [{"role": "muninn", "content": "ok"}]


def test_appending_after_an_interrupted_write_keeps_the_log_readable(
    started: LocalRunStore, muninn_home: Path
) -> None:
    started.append_message(RUN_ID, "auth", {"role": "muninn", "content": "ok"})
    path = muninn_home / "projects" / "demo" / "runs" / RUN_ID / "nodes" / "auth"
    with (path / "conversation.jsonl").open("a") as handle:
        handle.write('{"role": "assist')

    started.append_message(RUN_ID, "auth", {"role": "assistant", "content": "again"})

    assert [m["content"] for m in started.read_messages(RUN_ID, "auth")] == ["ok", "again"]


def test_reading_a_node_without_files_creates_nothing(
    started: LocalRunStore, muninn_home: Path
) -> None:
    assert started.read_messages(RUN_ID, "auth") == []
    assert not (muninn_home / "projects" / "demo" / "runs").exists()


def test_node_files_reject_unsafe_ids_and_unknown_runs(started: LocalRunStore) -> None:
    with pytest.raises(InvalidIdentifierError):
        started.write_node_result(RUN_ID, "../../escape", {})
    with pytest.raises(RunNotFoundError):
        started.write_node_result("20200101-000000-0000", "auth", {})


def test_database_holds_only_muninn_tables_so_langgraph_can_share_the_file(
    store: LocalRunStore, muninn_home: Path
) -> None:
    conn = sqlite3.connect(muninn_home / "muninn.db")
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()

    assert tables == {"projects", "runs", "node_runs"}


def test_the_resolved_flow_is_stored_in_the_run_folder(
    started: LocalRunStore, muninn_home: Path
) -> None:
    started.write_flow(RUN_ID, '{"name": "simple"}')

    assert started.read_flow(RUN_ID) == '{"name": "simple"}'
    run_folder = muninn_home / "projects" / "demo" / "runs" / RUN_ID
    assert (run_folder / "flow.json").exists()
    assert not (run_folder / "flow.json.tmp").exists()


def test_node_issues_are_written_as_json_and_read_back(
    started: LocalRunStore, muninn_home: Path
) -> None:
    issues = [{"where": "endpoints[0].path", "message": "not an OpenAPI path"}]

    assert started.read_node_issues(RUN_ID, "auth") == []
    started.write_node_issues(RUN_ID, "auth", issues)

    folder = muninn_home / "projects" / "demo" / "runs" / RUN_ID / "nodes" / "auth"
    assert json.loads((folder / "issues.json").read_text()) == issues
    assert [p.name for p in folder.iterdir()] == ["issues.json"]
    assert started.read_node_issues(RUN_ID, "auth") == issues


def test_reset_node_drops_its_result_conversation_and_issues_only(
    started: LocalRunStore,
) -> None:
    started.write_node_result(RUN_ID, "a", {"x": 1})
    started.append_message(RUN_ID, "a", {"role": "muninn"})
    started.write_node_issues(RUN_ID, "a", [{"where": "x", "message": "m"}])
    started.write_node_result(RUN_ID, "b", {"y": 2})
    started.write_node_issues(RUN_ID, "b", [{"where": "y", "message": "m"}])

    started.reset_node(RUN_ID, "a")
    started.reset_node(RUN_ID, "never-ran")

    assert started.read_node_result(RUN_ID, "a") is None
    assert started.read_messages(RUN_ID, "a") == []
    assert started.read_node_issues(RUN_ID, "a") == []
    assert started.read_node_result(RUN_ID, "b") == {"y": 2}
    assert started.read_node_issues(RUN_ID, "b") == [{"where": "y", "message": "m"}]


def test_a_tool_node_folder_keeps_its_result_execution_and_stderr(
    started: LocalRunStore, muninn_home: Path
) -> None:
    execution = {"argv": ["noir"], "exit_code": 0}

    assert started.read_node_exec(RUN_ID, "noir") is None
    assert started.read_node_stderr(RUN_ID, "noir") is None
    started.write_node_result(RUN_ID, "noir", {"schema": "tool-output/1"})
    started.write_node_exec(RUN_ID, "noir", execution)
    started.write_node_stderr(RUN_ID, "noir", "warning\n")

    folder = muninn_home / "projects" / "demo" / "runs" / RUN_ID / "nodes" / "noir"
    assert sorted(p.name for p in folder.iterdir()) == ["exec.json", "result.json", "stderr.log"]
    assert started.read_node_exec(RUN_ID, "noir") == execution
    assert started.read_node_stderr(RUN_ID, "noir") == "warning\n"


def test_reset_node_drops_the_execution_and_stderr_of_a_tool_node(started: LocalRunStore) -> None:
    started.write_node_exec(RUN_ID, "noir", {"exit_code": 0})
    started.write_node_stderr(RUN_ID, "noir", "")
    started.write_node_exec(RUN_ID, "other", {"exit_code": 0})

    started.reset_node(RUN_ID, "noir")

    assert started.read_node_exec(RUN_ID, "noir") is None
    assert started.read_node_stderr(RUN_ID, "noir") is None
    assert started.read_node_exec(RUN_ID, "other") == {"exit_code": 0}


def test_a_fresh_node_output_is_an_empty_folder_even_after_an_earlier_start(
    started: LocalRunStore, tmp_path: Path
) -> None:
    first = started.fresh_node_output(RUN_ID, "audit")
    (first / "deep").mkdir()
    (first / "deep" / "left.txt").write_text("left", encoding="utf-8")
    (first / "away").symlink_to(tmp_path)
    (tmp_path / "keep.txt").write_text("keep", encoding="utf-8")

    again = started.fresh_node_output(RUN_ID, "audit")

    assert again == first
    assert list(again.iterdir()) == []
    assert (tmp_path / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert started.node_output(RUN_ID, "audit") == again
    assert started.node_output(RUN_ID, "other") is None


def test_reset_node_drops_the_output_folder_of_an_audit_node(started: LocalRunStore) -> None:
    (started.fresh_node_output(RUN_ID, "audit") / "REPORT.md").write_text("x", encoding="utf-8")
    (started.fresh_node_output(RUN_ID, "other") / "REPORT.md").write_text("y", encoding="utf-8")

    started.reset_node(RUN_ID, "audit")

    assert started.node_output(RUN_ID, "audit") is None
    other = started.node_output(RUN_ID, "other")
    assert other is not None
    assert (other / "REPORT.md").read_text(encoding="utf-8") == "y"


def test_the_handles_of_a_node_have_a_file_in_its_folder_outside_the_output(
    started: LocalRunStore,
) -> None:
    handles = started.node_handles(RUN_ID, "audit")
    output = started.fresh_node_output(RUN_ID, "audit")

    assert handles.parent == output.parent
    assert handles != output
    assert not handles.exists()


def test_reset_node_drops_the_handles_of_that_node_only(started: LocalRunStore) -> None:
    for node in ("audit", "other"):
        handles = started.node_handles(RUN_ID, node)
        handles.parent.mkdir(parents=True, exist_ok=True)
        handles.write_text("{}", encoding="utf-8")

    started.reset_node(RUN_ID, "audit")

    assert not started.node_handles(RUN_ID, "audit").exists()
    assert started.node_handles(RUN_ID, "other").exists()


def test_a_copied_node_output_holds_the_files_and_links_of_the_source(
    started: LocalRunStore, tmp_path: Path
) -> None:
    source = tmp_path / "earlier-output"
    (source / "sub").mkdir(parents=True)
    (source / "sub" / "a.json").write_text("[]", encoding="utf-8")
    (source / "link").symlink_to("sub/a.json")
    (started.fresh_node_output(RUN_ID, "audit") / "stale.txt").write_text("x", encoding="utf-8")

    started.copy_node_output(source, RUN_ID, "audit")

    copied = started.node_output(RUN_ID, "audit")
    assert copied is not None
    assert sorted(p.relative_to(copied).as_posix() for p in copied.rglob("*")) == [
        "link",
        "sub",
        "sub/a.json",
    ]
    assert (copied / "link").readlink() == Path("sub/a.json")


def test_source_dir_is_inside_the_project_folder(store: LocalRunStore, muninn_home: Path) -> None:
    assert store.source_dir("demo") == muninn_home / "projects" / "demo" / "source"


def test_an_unknown_cost_is_kept_apart_from_a_zero_cost(started: LocalRunStore) -> None:
    started.save_node_run(node("auth", 0, cost_usd=None))
    started.save_node_run(node("report", 1, cost_usd=0.0))

    auth, report = started.list_node_runs(RUN_ID)
    assert (auth.cost_usd, report.cost_usd) == (None, 0.0)


OLD_NODE_RUNS = """
CREATE TABLE node_runs (
    run_id TEXT NOT NULL REFERENCES runs(id), node_id TEXT NOT NULL, position INTEGER NOT NULL,
    kind TEXT NOT NULL, status TEXT NOT NULL, started_at TEXT, ended_at TEXT,
    model TEXT, billing TEXT, input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0, cost_usd REAL NOT NULL DEFAULT 0,
    tool_calls INTEGER NOT NULL DEFAULT 0, error TEXT,
    PRIMARY KEY (run_id, node_id));
"""


def test_a_database_from_before_costs_were_computed_reads_them_as_unknown(
    muninn_home: Path,
) -> None:
    first = LocalRunStore(muninn_home)
    first.add_project(project())
    first.save_run(run())
    with closing(sqlite3.connect(muninn_home / "muninn.db")) as conn:
        conn.executescript("DROP TABLE node_runs;" + OLD_NODE_RUNS)
        conn.executemany(
            "INSERT INTO node_runs (run_id, node_id, position, kind, status, input_tokens, "
            "output_tokens, cost_usd) VALUES (?, ?, ?, 'agent', ?, ?, ?, ?)",
            [
                (RUN_ID, "endpoints", 0, "succeeded", 1200, 80, 0),
                (RUN_ID, "report", 1, "pending", 0, 0, 0),
                (RUN_ID, "priced", 2, "succeeded", 1200, 80, 0.0123),
            ],
        )
        conn.commit()

    migrated = LocalRunStore(muninn_home)
    endpoints, report, priced = migrated.list_node_runs(RUN_ID)

    assert (endpoints.input_tokens, endpoints.cost_usd) == (1200, None)
    assert report.cost_usd == 0.0
    assert priced.cost_usd == 0.0123
    migrated.save_node_run(node("endpoints", 0, cost_usd=None))
    assert LocalRunStore(muninn_home).list_node_runs(RUN_ID)[0].cost_usd is None


def test_two_readers_can_hold_a_run_at_once(started: LocalRunStore) -> None:
    with started.read_run(run()), started.read_run(run()):
        pass


def test_a_reader_is_refused_while_the_run_is_held_for_execution(started: LocalRunStore) -> None:
    with started.hold_run(run()), pytest.raises(RunInProgressError), started.read_run(run()):
        pass


def test_a_run_cannot_be_held_for_execution_while_a_reader_holds_it(
    started: LocalRunStore,
) -> None:
    with started.read_run(run()), pytest.raises(RunInProgressError), started.hold_run(run()):
        pass


def test_a_reader_does_not_make_the_run_count_as_held(started: LocalRunStore) -> None:
    with started.read_run(run()):
        assert not started.is_run_held(run())

    with started.hold_run(run()):
        assert started.is_run_held(run())


def test_a_table_that_references_runs_is_counted_and_emptied_without_being_named(
    started: LocalRunStore, muninn_home: Path
) -> None:
    store = started
    store.add_project(project("other"))
    store.save_run(run(id="20261114-153012-0000", project="other"))
    with closing(sqlite3.connect(muninn_home / "muninn.db")) as conn, conn:
        conn.execute(
            'CREATE TABLE "odd scores" (a TEXT, "run id" TEXT REFERENCES runs(id), b TEXT)'
        )
        conn.executemany(
            'INSERT INTO "odd scores" VALUES (?, ?, ?)',
            [("x", RUN_ID, "y"), ("x", RUN_ID, "z"), ("x", "20261114-153012-0000", "y")],
        )
        conn.execute("CREATE TABLE notes (run_id TEXT, text TEXT)")
        conn.execute("INSERT INTO notes VALUES (?, 'unrelated')", (RUN_ID,))

    removal = store.plan_project_removal("demo")
    store.delete_project_rows(removal)

    assert removal.score_records == 2
    with closing(sqlite3.connect(muninn_home / "muninn.db")) as conn:
        assert conn.execute('SELECT COUNT(*) FROM "odd scores"').fetchone() == (1,)
        assert conn.execute("SELECT COUNT(*) FROM notes").fetchone() == (1,)
    assert [saved.name for saved in store.list_projects()] == ["other"]


def test_a_reference_to_runs_written_in_another_case_is_found(
    started: LocalRunStore, muninn_home: Path
) -> None:
    with closing(sqlite3.connect(muninn_home / "muninn.db")) as conn, conn:
        conn.execute("CREATE TABLE shouted (run_id TEXT REFERENCES RUNS(ID))")
        conn.execute("INSERT INTO shouted VALUES (?)", (RUN_ID,))

    removal = started.plan_project_removal("demo")
    started.delete_project_rows(removal)

    assert removal.score_records == 1
    with closing(sqlite3.connect(muninn_home / "muninn.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM shouted").fetchone() == (0,)


def test_a_run_added_after_the_plan_stops_the_row_delete_and_changes_nothing(
    started: LocalRunStore,
) -> None:
    removal = started.plan_project_removal("demo")
    started.save_run(run(id="20261114-153012-9999"))

    with pytest.raises(ProjectChangedError, match="new run"):
        started.delete_project_rows(removal)

    assert [saved.id for saved in started.list_runs("demo")] == [RUN_ID, "20261114-153012-9999"]
    assert [saved.name for saved in started.list_projects()] == ["demo"]


def test_the_plan_of_a_removal_lists_the_runs_the_score_records_and_the_folder(
    started: LocalRunStore,
) -> None:
    started.project_dir("demo").mkdir(parents=True)

    removal = started.plan_project_removal("demo")

    assert removal.registered
    assert removal.run_ids == (RUN_ID,)
    assert removal.score_records == 0
    assert removal.directory == started.project_dir("demo")


def test_the_plan_for_a_folder_without_a_row_says_so_and_an_unknown_name_is_an_error(
    store: LocalRunStore,
) -> None:
    store.project_dir("ghost").mkdir(parents=True)

    leftover = store.plan_project_removal("ghost")

    assert not leftover.registered
    assert leftover.runs == ()
    with pytest.raises(ProjectNotFoundError):
        store.plan_project_removal("nope")
    with pytest.raises(InvalidIdentifierError):
        store.plan_project_removal("../ghost")


def subagent(number: int, **fields: object) -> SubagentRun:
    base: dict[str, object] = {
        "number": number,
        "role": "research",
        "model": "codex:gpt-6-luna",
        "billing": Billing.SUBSCRIPTION,
        "status": SubagentStatus.RUNNING,
        "started_at": T0,
    }
    return SubagentRun(**{**base, **fields})  # type: ignore[arg-type]


def test_sub_agent_records_replace_by_number_and_list_in_number_order(
    started: LocalRunStore,
) -> None:
    done = subagent(
        2,
        role="general",
        status=SubagentStatus.DONE,
        finished_at=T0,
        input_tokens=1_000,
        output_tokens=50,
        cached_input_tokens=600,
        cost_usd=0.012,
        model_calls=3,
        tool_calls=2,
    )
    for record in (subagent(10), subagent(2), done, subagent(1, cost_usd=None, error="refused")):
        started.save_subagent(RUN_ID, "audit", record)

    assert started.list_subagents(RUN_ID, "audit") == [
        subagent(1, cost_usd=None, error="refused"),
        done,
        subagent(10),
    ]
    assert started.list_subagents(RUN_ID, "other") == []


def test_a_sub_agent_record_keeps_its_agent_id(started: LocalRunStore) -> None:
    started.save_subagent(RUN_ID, "audit", subagent(1, agent_id="hunter-1"))
    started.save_subagent(RUN_ID, "audit", subagent(2))

    [first, second] = started.list_subagents(RUN_ID, "audit")

    assert (first.agent_id, second.agent_id) == ("hunter-1", None)


def test_a_sub_agent_record_stored_without_an_agent_id_still_loads(
    started: LocalRunStore, muninn_home: Path
) -> None:
    started.save_subagent(RUN_ID, "audit", subagent(1))
    [path] = muninn_home.rglob("agent.json")
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored.pop("agent_id", None)
    path.write_text(json.dumps(stored), encoding="utf-8")

    [record] = started.list_subagents(RUN_ID, "audit")

    assert record.agent_id is None


def test_each_sub_agent_has_its_own_conversation(started: LocalRunStore) -> None:
    started.append_message(RUN_ID, "audit", {"role": "muninn", "content": "task"})
    started.append_subagent_message(RUN_ID, "audit", 1, {"role": "main", "content": "one"})
    started.append_subagent_message(RUN_ID, "audit", 2, {"role": "main", "content": "two"})
    started.append_subagent_message(RUN_ID, "audit", 1, {"role": "assistant", "content": "a"})

    assert [m["content"] for m in started.read_subagent_messages(RUN_ID, "audit", 1)] == [
        "one",
        "a",
    ]
    assert [m["content"] for m in started.read_subagent_messages(RUN_ID, "audit", 2)] == ["two"]
    assert started.read_subagent_messages(RUN_ID, "audit", 3) == []
    assert [m["content"] for m in started.read_messages(RUN_ID, "audit")] == ["task"]


def test_reset_node_drops_the_sub_agent_records_of_an_audit_node(started: LocalRunStore) -> None:
    started.save_subagent(RUN_ID, "audit", subagent(1))
    started.append_subagent_message(RUN_ID, "audit", 1, {"role": "main", "content": "one"})
    started.save_subagent(RUN_ID, "other", subagent(1))

    started.reset_node(RUN_ID, "audit")

    assert started.list_subagents(RUN_ID, "audit") == []
    assert started.read_subagent_messages(RUN_ID, "audit", 1) == []
    assert started.list_subagents(RUN_ID, "other") == [subagent(1)]


def test_a_sub_agent_record_keeps_its_model_retries(started: LocalRunStore) -> None:
    started.save_subagent(RUN_ID, "audit", subagent(1, model_retries=3))

    [record] = started.list_subagents(RUN_ID, "audit")

    assert record.model_retries == 3


def test_a_sub_agent_record_stored_without_model_retries_still_loads(
    started: LocalRunStore, muninn_home: Path
) -> None:
    started.save_subagent(RUN_ID, "audit", subagent(1))
    [path] = muninn_home.rglob("agent.json")
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored.pop("model_retries", None)
    path.write_text(json.dumps(stored), encoding="utf-8")

    [record] = started.list_subagents(RUN_ID, "audit")

    assert record.model_retries == 0


def test_a_sub_agent_record_keeps_its_send_backs(started: LocalRunStore) -> None:
    started.save_subagent(RUN_ID, "audit", subagent(1, send_backs=2))

    [record] = started.list_subagents(RUN_ID, "audit")

    assert record.send_backs == 2


def test_a_sub_agent_record_stored_without_send_backs_still_loads(
    started: LocalRunStore, muninn_home: Path
) -> None:
    started.save_subagent(RUN_ID, "audit", subagent(1))
    [path] = muninn_home.rglob("agent.json")
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored.pop("send_backs", None)
    path.write_text(json.dumps(stored), encoding="utf-8")

    [record] = started.list_subagents(RUN_ID, "audit")

    assert record.send_backs == 0
