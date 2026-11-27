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


def test_a_run_of_a_slot_that_is_not_missing_must_be_used_by_the_reader(world: World) -> None:
    world.freeze()
    world.start()
    world.set_reader_output(runs=[APP_RUNS["a"]])

    result, reasons = read_reasons(world)

    assert result == "none"
    assert any(APP_RUNS["b"] in reason for reason in reasons), reasons


def test_a_reader_that_uses_every_run_of_the_slots_is_not_asked_for_more(world: World) -> None:
    world.freeze()
    world.start()

    result, _ = read_reasons(world)

    assert result == "pass"


def test_a_run_of_a_missing_slot_need_not_be_used_by_the_reader(world: World) -> None:
    world.freeze(runs=runs_with(world, may_fail=1))
    stop_app(world, "a")
    world.start()
    world.set_reader_output(runs=[APP_RUNS["b"]])

    result, _ = read_reasons(world)

    assert result == "pass"
