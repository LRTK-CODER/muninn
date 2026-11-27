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


def test_a_slot_that_exited_with_0_and_left_no_run_is_missing(world: World) -> None:
    world.freeze()
    world.muninn.reply("run", "start", "a", stdout="it printed no run line\n")
    world.start()
    world.set_reader_output(runs=[APP_RUNS["b"]])

    result, reasons = read_reasons(world)

    assert result == "none"
    assert any("r1-a" in reason and "no run" in reason for reason in reasons), reasons


def test_a_slot_that_left_no_run_is_allowed_by_may_fail(world: World) -> None:
    world.freeze(runs=runs_with(world, may_fail=1))
    world.muninn.reply("run", "start", "a", stdout="it printed no run line\n")
    world.start()
    world.set_reader_output(runs=[APP_RUNS["b"]])

    result, _ = read_reasons(world)

    assert result == "pass"
