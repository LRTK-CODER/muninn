from pathlib import Path

import pytest

from devgates.post import UnsourcedNumbersError, check, main
from gates.fake_gh import FakeGh


def test_a_body_file_named_title_is_checked_next_to_the_title(
    tmp_path: Path,
    fake_gh: FakeGh,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "title").write_text("F3 0.9 in the body\n")
    read = tmp_path / "read.txt"
    read.write_text("F3 0.221\n")
    fake_gh.reply("pr", "create")
    monkeypatch.chdir(tmp_path)

    code = main(
        ["--source", str(read), "--", "pr", "create", "--title", "F3 0.221", "--body-file", "title"]
    )

    seen = capsys.readouterr()
    assert code != 0, "the body was never checked"
    assert fake_gh.calls == []
    assert "0.9" in seen.err
    assert "F3 0.9 in the body" in seen.err


def test_a_title_and_a_body_file_named_title_both_report_their_unsourced_numbers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "title").write_text("F3 0.9 in the body\n")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(UnsourcedNumbersError) as refused:
        check(["pr", "create", "--title", "F3 0.8 in the title", "--body-file", "title"], [])

    assert sorted(found.number.text for found in refused.value.unsourced) == ["0.8", "0.9"]
    assert sorted(found.line_text for found in refused.value.unsourced) == [
        "F3 0.8 in the title",
        "F3 0.9 in the body",
    ]


def test_a_title_and_a_body_file_named_title_both_pass_when_both_are_sourced(
    tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "title").write_text("F3 0.221 in the body\n")
    (tmp_path / "read.txt").write_text("F3 0.221 and 0.232\n")
    fake_gh.reply("pr", "create")
    monkeypatch.chdir(tmp_path)
    arguments = ["pr", "create", "--title", "F3 0.232", "--body-file", "title"]

    checked = check(arguments, [Path("read.txt")])

    assert sorted(found.number.text for found in checked.findings) == ["0.221", "0.232"]
