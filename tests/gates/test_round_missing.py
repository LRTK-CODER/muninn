import json
from pathlib import Path
from typing import Any

import pytest

from gates.fake_gh import FakeGh
from gates.fake_muninn import APP_RUNS, World, build_world


@pytest.fixture
def world(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> World:
    return build_world(tmp_path, fake_gh, monkeypatch)


def runs_with(world: World, **changes: Any) -> dict[str, Any]:
    return {**world.rule_data()["runs"], **changes}


def read_reasons(world: World) -> tuple[str, list[str]]:
    assert world.read() == 0
    verdict = world.verdict()
    return verdict["result"], list(verdict["reasons"])


def stop_app(world: World, app: str, exit_code: int = 130) -> None:
    world.muninn.reply(
        "run", "start", app, stdout=f"Run {APP_RUNS[app]}: stopped\n", exit_code=exit_code
    )


def lose_slot(world: World, slot_id: str) -> None:
    manifest = world.manifest()
    for slot in manifest["slots"]:
        if slot["id"] == slot_id:
            slot.update(state="lost")
    (world.round_directory / "manifest.json").write_text(json.dumps(manifest))


def test_a_slot_that_exited_with_a_code_other_than_0_makes_the_verdict_none(world: World) -> None:
    world.freeze()
    stop_app(world, "a", 1)
    world.start()

    result, reasons = read_reasons(world)

    assert result == "none"
    assert any("r1-a" in reason and "exit" in reason for reason in reasons), reasons


def test_one_slot_that_exited_130_is_allowed_when_the_rule_allows_one(world: World) -> None:
    world.freeze(runs=runs_with(world, may_fail=1))
    stop_app(world, "a")
    world.start()
    world.set_reader_output(runs=[APP_RUNS["b"]])

    result, _ = read_reasons(world)

    assert result == "pass"


def test_two_slots_that_exited_130_are_too_many_when_the_rule_allows_one(world: World) -> None:
    world.freeze(runs=runs_with(world, may_fail=1, rounds=2))
    stop_app(world, "a")
    world.start()
    world.set_reader_output(runs=[APP_RUNS["b"]])

    result, reasons = read_reasons(world)

    assert result == "none"
    assert any("r1-a" in reason for reason in reasons)
    assert any("r2-a" in reason for reason in reasons)
    assert any("may_fail" in reason for reason in reasons)


def test_a_lost_slot_counts_as_missing_and_one_is_allowed_by_may_fail(world: World) -> None:
    world.freeze(runs=runs_with(world, may_fail=1))
    lose_slot(world, "r1-a")
    world.start()
    world.set_reader_output(runs=[APP_RUNS["b"]])

    result, _ = read_reasons(world)

    assert result == "pass"


def test_two_lost_slots_are_too_many_when_the_rule_allows_one(world: World) -> None:
    world.freeze(runs=runs_with(world, may_fail=1))
    lose_slot(world, "r1-a")
    lose_slot(world, "r1-b")
    world.start()

    result, reasons = read_reasons(world)

    assert result == "none"
    assert any("r1-a" in reason for reason in reasons), reasons
    assert any("r1-b" in reason for reason in reasons), reasons
