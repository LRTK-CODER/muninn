from pathlib import Path

import pytest

from audit_fixtures import needs_node
from closing.closing_support import Pool, Scratch, auditor, said
from fake_codex import fake_codex

PARENT_OVERRIDES = (
    "OPENAI_API_BASE",
    "OPENAI_BASE_URL",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "ALL_PROXY",
    "OPENAI_PROXY",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
)


def test_13_the_environment_of_the_command_holds_nothing_the_parent_shell_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    parent = {name: f"made-up-parent-{name.lower()}" for name in PARENT_OVERRIDES}
    for name, value in parent.items():
        monkeypatch.setenv(name, value)
    with fake_codex() as fake:
        env = Scratch(tmp_path, fake).env
    leaked = sorted(name for name, value in env.items() if value in parent.values())
    assert leaked == [], said(
        "13 no value of the parent shell's overrides reaches the command", leaked
    )
    assert env["OPENAI_BASE_URL"] == f"http://127.0.0.1:{fake.port}/v1", said(
        "13 the command is pointed at the fake", env["OPENAI_BASE_URL"]
    )


@needs_node
def test_14_a_scenario_sends_requests_only_to_its_fake_when_the_parent_points_elsewhere(
    monkeypatch: pytest.MonkeyPatch, pool: Pool
) -> None:
    with fake_codex() as elsewhere:
        decoy = f"http://127.0.0.1:{elsewhere.port}"
        for name in ("OPENAI_API_BASE", "OPENAI_BASE_URL"):
            monkeypatch.setenv(name, f"{decoy}/v1")
        for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "OPENAI_PROXY"):
            monkeypatch.setenv(name, decoy)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "made-up-parent-anthropic")
        monkeypatch.setenv("OPENAI_API_KEY", "made-up-parent-openai")
        scratch = pool.new("parent-points-elsewhere")
        started = scratch.start(
            "--budget", "5", script=auditor({"run_status": "complete"}), flow=pool.flows.agent
        )
        assert started.succeeded, said(
            "14 the scenario passes", (started.done.code, started.done.stdout[:200])
        )
        assert scratch.fake.requests, said("14 the scenario's own fake was asked")
        assert elsewhere.requests == [], said(
            "14 nothing was sent to the endpoint the parent set", len(elsewhere.requests)
        )
