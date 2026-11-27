import re
from pathlib import Path

import pytest

from devgates.round import main
from gates.fake_gh import FakeGh
from gates.fake_muninn import RESULT_URL, RULE_URL, World, build_world


@pytest.fixture
def world(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> World:
    return build_world(tmp_path, fake_gh, monkeypatch)


def comment_calls(fake_gh: FakeGh) -> list[list[str]]:
    return [call for call in fake_gh.calls if call[:2] == ["issue", "comment"]]


def rule_with_prose(world: World, prose: str) -> Path:
    path = world.write_rule()
    path.write_text(path.read_text().replace("The rule of the round.", prose))
    return path


def test_a_rule_with_a_measured_number_in_its_prose_that_no_source_holds_is_not_frozen(
    world: World, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    path = rule_with_prose(world, "The baseline scored 0.221 on the sink reading.")
    world.gh_posts(RULE_URL)
    world.comment_says(path.read_text())

    code = main(["freeze", str(path)])

    err = capsys.readouterr().err
    assert code != 0
    assert "0.221" in err, "the refusal names the number"
    assert comment_calls(fake_gh) == [], "nothing was posted"
    assert not world.round_directory.exists(), "nothing was stored"


def test_a_rule_whose_prose_number_is_in_a_file_given_with_source_is_frozen_and_posted(
    world: World, fake_gh: FakeGh, tmp_path: Path
) -> None:
    path = rule_with_prose(world, "The baseline scored 0.221 on the sink reading.")
    source = tmp_path / "baseline-table.txt"
    source.write_text("sink F3 0.221\n")
    world.gh_posts(RULE_URL)
    world.comment_says(path.read_text())

    code = main(["freeze", str(path), "--source", str(source)])

    assert code == 0
    assert comment_calls(fake_gh) == [["issue", "comment", "314", "--body-file", str(path)]]
    assert (world.round_directory / "manifest.json").is_file()


def test_a_rule_whose_prose_number_is_in_a_file_the_rule_names_is_frozen(
    world: World, fake_gh: FakeGh
) -> None:
    world.baseline.write_text("# baseline\n20261126-000000-bbbb\nthe sink F3 was 0.221\n")
    path = rule_with_prose(world, "The baseline scored 0.221 on the sink reading.")
    world.gh_posts(RULE_URL)
    world.comment_says(path.read_text())

    assert main(["freeze", str(path)]) == 0
    assert len(comment_calls(fake_gh)) == 1


def test_a_number_of_the_round_block_is_declared_and_needs_no_source(
    world: World, fake_gh: FakeGh
) -> None:
    path = rule_with_prose(world, "The line is 0.05 on the paired F3.")
    world.gh_posts(RULE_URL)
    world.comment_says(path.read_text())

    assert main(["freeze", str(path)]) == 0
    assert len(comment_calls(fake_gh)) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"act": {"pass": "The baseline scored 0.221.", "fail": "Claude reports.", "none": "None."}},
        {"floors": [], "no_floor": "No app has a floor, the sink reading was 0.221 on all."},
    ],
    ids=["act", "no_floor"],
)
def test_a_measured_number_in_a_text_field_of_the_round_block_is_not_declared(
    world: World, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str], changes: dict[str, object]
) -> None:
    path = world.write_rule(**changes)
    world.gh_posts(RULE_URL)
    world.comment_says(path.read_text())

    code = main(["freeze", str(path)])

    assert code != 0
    assert "0.221" in capsys.readouterr().err, "the refusal names the number"
    assert comment_calls(fake_gh) == [], "nothing was posted"
    assert not world.round_directory.exists(), "nothing was stored"


def test_the_settings_of_the_round_block_are_declared_as_they_are_spelled(
    world: World, fake_gh: FakeGh
) -> None:
    path = world.write_rule()
    spelled = path.read_text().replace("ceiling_usd: 10", "ceiling_usd: 12.50")
    spelled = spelled.replace("- 0.05\n", "- 0.050\n").replace("- '1'", "- '0.50'")
    assert all(number in spelled for number in ("12.50", "0.050", "0.50"))
    path.write_text(spelled)
    world.gh_posts(RULE_URL)
    world.comment_says(spelled)

    assert main(["freeze", str(path)]) == 0
    assert len(comment_calls(fake_gh)) == 1


def read_round(world: World) -> None:
    world.freeze()
    assert world.start() == 0
    assert world.read() == 0


def test_a_result_with_a_number_in_its_notes_that_no_record_of_the_round_holds_is_not_posted(
    world: World, fake_gh: FakeGh, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    read_round(world)
    posts = len(comment_calls(fake_gh))
    notes = tmp_path / "notes.md"
    notes.write_text("12 right, 4 wrong, 10 of 15.\n")
    world.gh_posts(RESULT_URL)

    code = main(["post", "probe-314", "--notes", str(notes)])

    err = capsys.readouterr().err
    assert code != 0
    assert "10 of 15" in err, "the refusal names the number"
    assert len(comment_calls(fake_gh)) == posts, "nothing was posted"
    assert not (world.round_directory / "posted.txt").exists(), "nothing was recorded as posted"


def test_a_result_whose_note_number_is_in_the_verdict_is_posted(
    world: World, fake_gh: FakeGh, tmp_path: Path
) -> None:
    read_round(world)
    notes = tmp_path / "notes.md"
    notes.write_text("The paired F3 moved by 0.08.\n")
    world.gh_posts(RESULT_URL)

    code = main(["post", "probe-314", "--notes", str(notes)])

    assert code == 0
    assert comment_calls(fake_gh)[-1][:3] == ["issue", "comment", "314"]
    assert (world.round_directory / "posted.txt").read_text().strip() == RESULT_URL


def test_a_result_whose_note_number_is_in_a_file_given_with_source_is_posted(
    world: World, fake_gh: FakeGh, tmp_path: Path
) -> None:
    read_round(world)
    notes = tmp_path / "notes.md"
    notes.write_text("Found 9 of 15 on the sink reading.\n")
    table = tmp_path / "table.txt"
    table.write_text("vampi 9/15\n")
    world.gh_posts(RESULT_URL)

    assert main(["post", "probe-314", "--notes", str(notes), "--source", str(table)]) == 0
    assert (world.round_directory / "posted.txt").is_file()


def test_a_refused_result_can_be_posted_after_the_notes_are_fixed(
    world: World, fake_gh: FakeGh, tmp_path: Path
) -> None:
    read_round(world)
    notes = tmp_path / "notes.md"
    notes.write_text("It scored 0.5.\n")
    world.gh_posts(RESULT_URL)
    assert main(["post", "probe-314", "--notes", str(notes)]) != 0
    notes.write_text("It scored well.\n")

    assert main(["post", "probe-314", "--notes", str(notes)]) == 0
    assert (world.round_directory / "posted.txt").is_file()


def test_a_floor_spelled_with_a_minus_after_a_comma_is_declared_as_it_is_spelled(
    world: World, fake_gh: FakeGh
) -> None:
    path = world.write_rule()
    text = re.sub(
        r"floors:\n(?:(?:- |  ).*\n)+", 'floors: [[f3_delta,">",-0.1]]\n', path.read_text()
    )
    assert ",-0.1]]" in text
    path.write_text(text)
    world.gh_posts(RULE_URL)
    world.comment_says(text)

    assert main(["freeze", str(path)]) == 0
    assert len(comment_calls(fake_gh)) == 1


def test_freeze_prints_the_file_and_the_line_each_measured_number_was_found_in_before_the_comment(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = rule_with_prose(world, "The baseline scored 0.221 on the sink reading.")
    source = tmp_path / "baseline-table.txt"
    source.write_text("a header\nsink F3 0.221\n")
    world.gh_posts(RULE_URL)
    world.comment_says(path.read_text())

    assert main(["freeze", str(path), "--source", str(source)]) == 0

    out = capsys.readouterr().out
    found = [line for line in out.splitlines() if "0.221" in line and f"{source}:2" in line]
    assert len(found) == 1, out
    assert f"{path}:1" in found[0]
    assert out.index(found[0]) < out.index("Frozen round")


def test_post_prints_the_file_and_the_line_each_measured_number_was_found_in_before_the_url(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    read_round(world)
    capsys.readouterr()
    notes = tmp_path / "notes.md"
    notes.write_text("Found 9 of 15 on the sink reading.\n")
    table = tmp_path / "table.txt"
    table.write_text("a header\nvampi 9/15\n")
    world.gh_posts(RESULT_URL)

    assert main(["post", "probe-314", "--notes", str(notes), "--source", str(table)]) == 0

    out = capsys.readouterr().out
    found = [line for line in out.splitlines() if "9 of 15" in line and f"{table}:2" in line]
    assert len(found) == 1, out
    assert out.index(found[0]) < out.index(f"Posted: {RESULT_URL}")
    assert (world.round_directory / "posted.txt").read_text().strip() == RESULT_URL
