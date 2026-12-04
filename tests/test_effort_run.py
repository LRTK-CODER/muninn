from pathlib import Path

from fake_codex import FakeCodex, call_reply, text_reply
from muninn.adapters.run_store import LocalRunStore
from test_codex_run import (
    FLOW,
    _demo_schemas,
    run_cli,
    server,
    store,
)

__all__ = ["_demo_schemas", "server", "store"]


def flow_with_effort(tmp_path: Path) -> Path:
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "files.md").write_text("Find the source files.", encoding="utf-8")
    (tmp_path / "prompts" / "report.md").write_text("Write the report.", encoding="utf-8")
    path = tmp_path / "flow.yaml"
    path.write_text(
        FLOW.replace("    output: files\n", "    output: files\n    effort: high\n"),
        encoding="utf-8",
    )
    return path


def test_a_node_with_an_effort_sends_it_to_codex_and_a_node_without_one_sends_none(
    server: FakeCodex, muninn_home: Path, store: LocalRunStore, tmp_path: Path
) -> None:
    server.replies.extend(
        [
            text_reply("Found them."),
            call_reply("Files", {"files": ["README.md"]}),
            text_reply("Writing."),
            call_reply("Summary", {"text": "one entry"}),
        ]
    )

    result = run_cli(
        server, muninn_home, "start", "demo", "--flow", str(flow_with_effort(tmp_path))
    )

    assert result.exit_code == 0, result.output
    by_node: dict[str, list[object]] = {"Find the source files.": [], "Write the report.": []}
    for payload in server.payloads():
        by_node[payload["instructions"].splitlines()[0]].append(
            payload.get("reasoning", {}).get("effort")
        )
    assert by_node == {
        "Find the source files.": ["high", "high"],
        "Write the report.": [None, None],
    }
