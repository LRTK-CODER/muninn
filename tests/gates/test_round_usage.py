from pathlib import Path

import pytest

from gates.fake_gh import FakeGh
from gates.fake_muninn import World, build_world, usage_line


@pytest.fixture
def world(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> World:
    return build_world(tmp_path, fake_gh, monkeypatch)


def start_with(world: World, status: str) -> int:
    world.freeze()
    world.muninn.reply("auth", "status", stdout=status)
    return world.start()


def test_a_flow_on_the_codex_login_is_held_back_when_the_5_hour_usage_is_over_60_percent(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    code = start_with(world, usage_line(five=61, week=20))

    assert code == 3
    assert world.muninn.started("run", "start") == []
    assert "Codex 5-hour usage is 61%" in capsys.readouterr().out


def test_usage_on_the_two_limits_does_not_hold_a_slot_back(world: World) -> None:
    assert start_with(world, usage_line(five=60, week=70)) == 0

    assert len(world.muninn.started("run", "start")) == 2


def test_a_line_that_shows_only_the_week_is_checked_on_the_week(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert start_with(world, usage_line(five=None, week=73)) == 3

    assert "Codex 7-day usage is 73%" in capsys.readouterr().out


def test_a_line_that_shows_only_the_5_hours_is_checked_on_the_5_hours(world: World) -> None:
    assert start_with(world, usage_line(five=10, week=None)) == 0

    assert len(world.muninn.started("run", "start")) == 2


def test_a_line_that_shows_only_the_5_hours_over_the_limit_holds_the_slot_back(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert start_with(world, usage_line(five=61, week=None)) == 3

    assert world.muninn.started("run", "start") == []
    assert "Codex 5-hour usage is 61%" in capsys.readouterr().out


def test_a_line_that_shows_neither_window_does_not_start_a_slot(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert start_with(world, usage_line(five=None, week=None)) == 3

    assert world.muninn.started("run", "start") == []
    assert "shows neither the 5-hour nor the 7-day usage" in capsys.readouterr().out
