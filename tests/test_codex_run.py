import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from langchain_openai.chatgpt_oauth import _ChatGPTToken, _FileChatGPTOAuthTokenProvider
from typer.testing import CliRunner, Result

from demo import SCHEMAS, create_project
from fake_codex import FakeCodex, call_reply, fake_codex, id_token, text_reply, usage_limit_reply
from muninn.adapters.codex import CodexProvider, auth_path
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core.models import NodeStatus, RunStatus
from muninn.core.results import RESULT_SCHEMAS

runner = CliRunner()

FLOW = """\
name: audit
model: codex:gpt-fake
nodes:
  - id: files
    kind: agent
    prompt: prompts/files.md
    tools: [list_files]
    output: files
  - id: report
    kind: agent
    prompt: prompts/report.md
    output: summary
"""

RESET_EPOCH = 1_900_000_000


@pytest.fixture(autouse=True)
def _demo_schemas(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, schema in SCHEMAS.items():
        monkeypatch.setitem(RESULT_SCHEMAS, name, schema)


@pytest.fixture
def server(muninn_home: Path) -> Iterator[FakeCodex]:
    _FileChatGPTOAuthTokenProvider(path=auth_path(muninn_home)).save(
        _ChatGPTToken(
            access_token="FAKE-ACCESS",
            refresh_token="FAKE-REFRESH",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            account_id="acct-fake",
            id_token=id_token(),
        )
    )
    with fake_codex() as fake:
        yield fake


@pytest.fixture
def store(muninn_home: Path, tmp_path: Path) -> LocalRunStore:
    store = LocalRunStore(muninn_home)
    create_project(store, tmp_path)
    return store


@pytest.fixture
def flow(tmp_path: Path) -> Path:
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "files.md").write_text("Find the source files.", encoding="utf-8")
    (tmp_path / "prompts" / "report.md").write_text("Write the report.", encoding="utf-8")
    path = tmp_path / "flow.yaml"
    path.write_text(FLOW, encoding="utf-8")
    return path


def run_cli(server: FakeCodex, muninn_home: Path, *args: str) -> Result:
    provider = CodexProvider(muninn_home, server.client(), server.token_url)
    return runner.invoke(app, ["run", *args], obj={"model_provider": provider})


def run_id_in(result: Result) -> str:
    match = re.search(r"Run (\d{8}-\d{6}-[0-9a-f]{4}):", result.output)
    assert match, result.output
    return match.group(1)


def test_a_flow_runs_end_to_end_through_the_codex_endpoint(
    server: FakeCodex, muninn_home: Path, store: LocalRunStore, flow: Path
) -> None:
    server.replies.extend(
        [
            call_reply("list_files", {"path": "."}),
            text_reply("Found them."),
            call_reply("Files", {"files": ["README.md", "api_views/"]}),
            text_reply("Writing."),
            call_reply("Summary", {"text": "two entries"}),
        ]
    )

    result = run_cli(server, muninn_home, "start", "demo", "--flow", str(flow))

    assert result.exit_code == 0, result.output
    run_id = run_id_in(result)
    assert store.read_node_result(run_id, "files") == {
        "schema": "files/1",
        "files": ["README.md", "api_views/"],
    }
    assert store.read_node_result(run_id, "report") == {
        "schema": "summary/1",
        "text": "two entries",
    }
    assert len(server.requests) == 5
    assert {seen.headers["authorization"] for seen in server.requests} == {"Bearer FAKE-ACCESS"}
    nodes = {n.node_id: n for n in store.list_node_runs(run_id)}
    assert nodes["files"].tool_calls == 1
    assert nodes["files"].input_tokens == 30
    assert "FAKE-ACCESS" not in result.output


def test_the_final_answer_is_asked_for_in_strict_mode(
    server: FakeCodex, muninn_home: Path, store: LocalRunStore, flow: Path
) -> None:
    server.replies.extend(
        [
            text_reply("Found them."),
            call_reply("Files", {"files": ["README.md"]}),
            text_reply("Writing."),
            call_reply("Summary", {"text": "one entry"}),
        ]
    )

    result = run_cli(server, muninn_home, "start", "demo", "--flow", str(flow))

    assert result.exit_code == 0, result.output
    final_tools = [
        tool
        for payload in server.payloads()
        for tool in payload.get("tools", [])
        if tool["name"] in {"Files", "Summary"}
    ]
    assert [tool["name"] for tool in final_tools] == ["Files", "Summary"]
    assert all(tool["strict"] is True for tool in final_tools)


def test_a_usage_limit_stops_the_run_and_resume_finishes_it(
    server: FakeCodex, muninn_home: Path, store: LocalRunStore, flow: Path
) -> None:
    server.replies.extend(
        [
            call_reply("list_files", {"path": "."}),
            text_reply("Found them."),
            call_reply("Files", {"files": ["README.md"]}),
            usage_limit_reply(RESET_EPOCH),
        ]
    )

    stopped = run_cli(server, muninn_home, "start", "demo", "--flow", str(flow))

    run_id = run_id_in(stopped)
    assert stopped.exit_code == 130
    reset = datetime.fromtimestamp(RESET_EPOCH, UTC).astimezone().strftime("%Y-%m-%d %H:%M %Z")
    assert f"Stopped because: ChatGPT usage limit reached; resets at {reset}" in (
        stopped.output.replace("\n", " ")
    )
    assert f"Resume with: muninn run resume {run_id}" in stopped.output
    [run] = store.list_runs()
    assert run.status is RunStatus.STOPPED
    statuses = {n.node_id: n.status for n in store.list_node_runs(run_id)}
    assert statuses == {"files": NodeStatus.SUCCEEDED, "report": NodeStatus.FAILED}
    assert len(server.requests) == 4

    server.replies.extend([text_reply("Writing."), call_reply("Summary", {"text": "one entry"})])
    resumed = run_cli(server, muninn_home, "resume", run_id)

    assert resumed.exit_code == 0, resumed.output
    assert store.read_node_result(run_id, "report") == {"schema": "summary/1", "text": "one entry"}
    assert len(server.requests) == 6
