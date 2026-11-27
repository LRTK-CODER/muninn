import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from gates.fake_gh import FakeGh
from gates.fake_muninn import World, build_world, usage_line
from muninn.adapters.run_store import LocalRunStore
from muninn.core.models import Project, Run, RunStatus

STORED = "20261126-120000-abcd"


@pytest.fixture
def world(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setenv("MUNINN_HOME", str(tmp_path / "muninn-home"))
    return build_world(tmp_path, fake_gh, monkeypatch)


def store_flow(world: World, model: str, run_id: str = STORED) -> None:
    flow = {"name": "stored", "model": model, "nodes": [{"id": "audit", "model": model}]}
    store = LocalRunStore(world.root.parent / "muninn-home")
    began = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)
    store.add_project(Project("p", "/x", "snap", began))
    run = Run(
        id=run_id,
        project="p",
        flow_name="stored",
        flow_sha256="hash",
        source_snapshot="snap",
        status=RunStatus.SUCCEEDED,
        started_at=began,
    )
    store.create_run(run)
    store.write_flow(run_id, json.dumps(flow))


def runs(*command: str) -> dict[str, object]:
    return {"command": list(command), "rounds": 1, "parallel": 1}


def refusal(world: World, capsys: pytest.CaptureFixture[str]) -> str:
    assert world.start() == 2
    assert world.muninn.started("run") == []
    assert world.muninn.started("node") == []
    return capsys.readouterr().err


def test_a_chat_on_a_run_of_an_openai_flow_needs_only_the_openai_cap(world: World) -> None:
    store_flow(world, "openai:gpt-6-luna")
    world.freeze(runs=runs("node", "chat", STORED, "audit", "--message", "hi", "--budget", "1"))
    world.muninn.reply("node", "chat", stdout="an answer\n")

    assert world.start() == 0

    assert len(world.muninn.started("node", "chat")) == 1


def test_a_resume_of_a_run_of_an_openai_flow_without_an_openai_cap_is_refused(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    store_flow(world, "openai:gpt-6-luna")
    world.freeze(runs=runs("run", "resume", STORED, "--budget", "1"))
    world.muninn.set_cap("openai", None)

    said = refusal(world, capsys)

    assert "billed to the openai API" in said
    assert "anthropic" not in said


def test_the_run_may_come_after_the_options(world: World) -> None:
    store_flow(world, "openai:gpt-6-luna")
    world.freeze(runs=runs("run", "resume", "--budget", "1", STORED))
    world.muninn.reply("run", "resume", stdout="")

    assert world.start() == 0


def test_a_rerun_without_a_flow_takes_the_providers_of_the_stored_run(world: World) -> None:
    store_flow(world, "openai:gpt-6-luna")
    world.freeze(runs=runs("run", "rerun", STORED, "--from", "audit", "--budget", "1"))
    world.muninn.reply("run", "rerun", stdout="")

    assert world.start() == 0


def test_a_rerun_with_a_flow_file_takes_the_providers_of_that_file(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    store_flow(world, "codex:gpt-6-luna")
    command = ("run", "rerun", STORED, "--from", "audit", "--flow", "flows/api.yaml")
    world.freeze(runs=runs(*command, "--budget", "1"))
    world.muninn.set_cap("openai", None)

    assert "billed to the openai API" in refusal(world, capsys)


def test_a_resume_of_a_run_of_a_codex_flow_is_held_back_on_the_codex_usage(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    store_flow(world, "codex:gpt-6-luna")
    world.freeze(runs=runs("run", "resume", STORED, "--budget", "1"))
    world.muninn.reply("auth", "status", stdout=usage_line(five=0, week=73))

    assert world.start() == 3

    assert "Codex 7-day usage is 73%" in capsys.readouterr().out


def test_a_command_on_a_run_that_is_not_in_the_store_is_refused(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze(runs=runs("run", "resume", "20261126-999999-ffff", "--budget", "1"))

    said = refusal(world, capsys)

    assert "20261126-999999-ffff" in said
    assert "not in the store" in said
