import json
from pathlib import Path

import pytest

from gates.fake_gh import FakeGh
from gates.fake_muninn import World, build_world


@pytest.fixture
def world(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> World:
    return build_world(tmp_path, fake_gh, monkeypatch)


def github_cannot_be_read(world: World) -> None:
    replies = world.gh.directory / "replies.json"
    known = json.loads(replies.read_text())
    replies.write_text(json.dumps([reply for reply in known if reply["prefix"][0] != "api"]))


def test_a_read_that_cannot_reach_the_rule_comment_stores_nothing_and_fails(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze()
    assert world.start() == 0
    github_cannot_be_read(world)
    capsys.readouterr()

    code = world.read()

    assert code != 0
    assert "cannot be read from GitHub" in capsys.readouterr().err
    assert not (world.round_directory / "verdict.json").exists()
    assert not (world.round_directory / "read.txt").exists()


def test_a_round_whose_comment_could_not_be_read_can_be_read_again(world: World) -> None:
    world.freeze()
    assert world.start() == 0
    rule_text = world.rule_path.read_text()
    github_cannot_be_read(world)
    assert world.read() != 0
    world.comment_says(rule_text)

    assert world.read() == 0

    assert world.verdict()["result"] == "pass"


def test_a_start_that_cannot_reach_the_rule_comment_runs_nothing(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze()
    github_cannot_be_read(world)

    assert world.start() == 2

    assert "cannot be read from GitHub" in capsys.readouterr().err
    assert world.muninn.started("run") == []


def test_a_comment_that_was_read_and_differs_is_still_a_stored_none(world: World) -> None:
    world.freeze()
    assert world.start() == 0
    world.comment_says(world.rule_path.read_text() + "\nChanged.\n")

    assert world.read() == 0

    assert world.verdict()["result"] == "none"
