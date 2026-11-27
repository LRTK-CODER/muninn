import hashlib
from pathlib import Path

import pytest

from devgates.round import main
from devgates.round_post import sha256_text
from gates.fake_gh import FakeGh
from gates.fake_muninn import FROZEN_AT, RESULT_URL, RULE_URL, World, build_world


@pytest.fixture
def world(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> World:
    return build_world(tmp_path, fake_gh, monkeypatch)


def test_a_round_walks_from_freeze_to_post(world: World, fake_gh: FakeGh) -> None:
    notes = world.root / "notes.md"
    notes.write_text("The round ran under the rule above.\n")
    world.freeze()
    rule_text = world.rule_path.read_text()
    assert world.start() == 0
    assert world.read() == 0
    world.gh_posts(RESULT_URL)
    world.comment_says("the result", comment_id=888)

    assert main(["post", "probe-314", "--notes", str(notes)]) == 0

    posts = [call for call in fake_gh.calls if call[:2] == ["issue", "comment"]]
    assert [call[:4] for call in posts] == [["issue", "comment", "314", "--body-file"]] * 2
    assert posts[0][4] == str(world.rule_path)
    sent = Path(posts[1][4]).read_text()
    assert sent.startswith("## Round `probe-314`: pass")
    assert f"The rule was frozen at {FROZEN_AT}: {RULE_URL}" in sent
    assert "**What happens now (pass).** Claude merges." in sent
    assert "- paired_f3_delta: 0.08" in sent
    assert "table of the reader" in sent
    assert "The round ran under the rule above." in sent
    manifest = world.manifest()
    assert manifest["comment_id"] == 777
    assert manifest["frozen_at"] == FROZEN_AT
    assert manifest["body_sha256"] == sha256_text(rule_text)
    assert (
        manifest["files"][str(world.reader)]
        == hashlib.sha256(world.reader.read_bytes()).hexdigest()
    )
    assert (
        manifest["files"][str(world.baseline)]
        == hashlib.sha256(world.baseline.read_bytes()).hexdigest()
    )


def test_the_result_of_a_round_is_posted_once(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze()
    world.start()
    world.read()
    world.gh_posts(RESULT_URL)
    world.comment_says("the result", comment_id=888)
    assert main(["post", "probe-314"]) == 0
    capsys.readouterr()

    assert main(["post", "probe-314"]) == 2

    assert "is posted already" in capsys.readouterr().err


def test_a_round_without_a_verdict_is_not_posted(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze()

    assert main(["post", "probe-314"]) == 2

    assert "has no verdict to post" in capsys.readouterr().err


def test_a_round_name_that_is_frozen_is_refused_a_second_time(
    world: World, capsys: pytest.CaptureFixture[str], fake_gh: FakeGh
) -> None:
    world.freeze()
    posts = len([call for call in fake_gh.calls if call[:2] == ["issue", "comment"]])

    assert main(["freeze", str(world.rule_path)]) == 2

    assert "is frozen already" in capsys.readouterr().err
    assert len([call for call in fake_gh.calls if call[:2] == ["issue", "comment"]]) == posts


def test_a_rule_with_problems_is_not_posted(
    world: World, capsys: pytest.CaptureFixture[str], fake_gh: FakeGh
) -> None:
    path = world.write_rule(ceiling_usd=0)

    assert main(["freeze", str(path)]) == 2

    assert "ceiling_usd must be a number above 0" in capsys.readouterr().err
    assert fake_gh.calls == []


def test_a_reader_file_that_does_not_exist_is_not_posted(
    world: World, capsys: pytest.CaptureFixture[str], fake_gh: FakeGh
) -> None:
    path = world.write_rule(reader={"script": str(world.root / "nowhere.py"), "also": []})

    assert main(["freeze", str(path)]) == 2

    assert "nowhere.py that the rule names does not exist" in capsys.readouterr().err
    assert fake_gh.calls == []


def test_a_comment_that_comes_back_changed_is_not_frozen(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    path = world.write_rule()
    world.gh_posts(RULE_URL)
    world.comment_says("some other text")

    assert main(["freeze", str(path)]) == 2

    assert "another text" in capsys.readouterr().err
    assert not (world.round_directory / "manifest.json").exists()


def test_status_lists_the_slots_and_the_verdict(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze()
    world.start()
    world.read()
    capsys.readouterr()

    assert main(["status", "probe-314"]) == 0

    printed = capsys.readouterr().out
    assert "r1-a: done, exit code 0" in printed
    assert "Verdict: pass" in printed
