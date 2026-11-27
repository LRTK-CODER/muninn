import json
from pathlib import Path

import pytest

from devgates.round import main
from gates.fake_gh import FakeGh
from gates.fake_muninn import RESULT_URL, World, build_world


@pytest.fixture
def world(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> World:
    return build_world(tmp_path, fake_gh, monkeypatch)


def read_round(world: World) -> None:
    world.freeze()
    assert world.start() == 0
    assert world.read() == 0


def test_a_posted_result_is_recorded_even_when_the_comment_cannot_be_read_back(
    world: World, fake_gh: FakeGh
) -> None:
    read_round(world)
    world.gh_posts(RESULT_URL)

    assert main(["post", "probe-314"]) == 0

    assert (world.round_directory / "posted.txt").read_text().strip() == RESULT_URL
    asked = [call for call in fake_gh.calls if call[:1] == ["api"] and "888" in call[1]]
    assert asked == [], "post does not read the comment back"


def test_a_second_post_after_a_posted_result_is_refused_and_posts_nothing(
    world: World, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    read_round(world)
    world.gh_posts(RESULT_URL)
    assert main(["post", "probe-314"]) == 0
    posts = len([call for call in fake_gh.calls if call[:2] == ["issue", "comment"]])
    capsys.readouterr()

    assert main(["post", "probe-314"]) == 2

    assert "is posted already" in capsys.readouterr().err
    assert len([call for call in fake_gh.calls if call[:2] == ["issue", "comment"]]) == posts


def test_a_post_whose_answer_has_no_url_is_still_recorded(world: World) -> None:
    read_round(world)
    replies = world.gh.directory / "replies.json"
    known = [r for r in json.loads(replies.read_text()) if r["prefix"] != ["issue", "comment"]]
    known.append({"prefix": ["issue", "comment"], "stdout": "done\n", "stderr": "", "exit_code": 0})
    replies.write_text(json.dumps(known))

    assert main(["post", "probe-314"]) == 0

    assert (world.round_directory / "posted.txt").read_text().strip() == "done"
