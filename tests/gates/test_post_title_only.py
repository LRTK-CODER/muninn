from pathlib import Path

import pytest

from devgates.post import main
from gates.fake_gh import FakeGh


@pytest.mark.parametrize("noun", ["issue", "pr"])
@pytest.mark.parametrize(
    "title_arguments",
    [["--title", "A new title"], ["--title=A new title"], ["-t", "A new title"]],
    ids=["long", "long-equals", "short"],
)
def test_a_title_alone_may_be_edited(
    noun: str, title_arguments: list[str], fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_gh.reply(noun, "edit", stdout="https://github.com/o/r/issues/5\n")
    arguments = [noun, "edit", "5", *title_arguments]

    code = main(["--", *arguments])

    assert code == 0, capsys.readouterr().err
    assert fake_gh.calls == [arguments]


@pytest.mark.parametrize("noun", ["issue", "pr"])
def test_a_number_in_a_title_that_is_edited_alone_needs_a_source(
    noun: str, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_gh.reply(noun, "edit")

    code = main(["--", noun, "edit", "5", "--title", "F3 is 0.9 now"])

    seen = capsys.readouterr()
    assert code != 0
    assert fake_gh.calls == []
    assert "0.9" in seen.err
    assert "title" in seen.err


@pytest.mark.parametrize("noun", ["issue", "pr"])
def test_a_sourced_number_in_a_title_that_is_edited_alone_passes(
    noun: str, tmp_path: Path, fake_gh: FakeGh
) -> None:
    read = tmp_path / "read.txt"
    read.write_text("F3 0.221\n")
    fake_gh.reply(noun, "edit")
    arguments = [noun, "edit", "5", "--title", "F3 is 0.221 now"]

    assert main(["--source", str(read), "--", *arguments]) == 0
    assert fake_gh.calls == [arguments]


@pytest.mark.parametrize(
    "arguments",
    [
        ["issue", "edit", "5"],
        ["pr", "edit", "5"],
        ["issue", "edit", "5", "--add-label", "bug"],
        ["pr", "edit", "5", "--base", "main"],
        ["issue", "create", "--title", "A title"],
        ["pr", "create", "--title", "A title"],
        ["issue", "comment", "5", "--title", "A title"],
        ["pr", "comment", "5", "--title", "A title"],
        ["pr", "review", "5", "--title", "A title"],
    ],
    ids=" ".join,
)
def test_every_other_command_without_a_body_file_is_still_refused(
    arguments: list[str], fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_gh.reply(*arguments[:2])

    code = main(["--", *arguments])

    assert code != 0
    assert fake_gh.calls == []
    assert "--body-file" in capsys.readouterr().err


def test_a_title_edited_with_a_body_file_checks_both(
    tmp_path: Path, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    body = tmp_path / "body.md"
    body.write_text("F3 0.8\n")
    fake_gh.reply("issue", "edit")

    code = main(["--", "issue", "edit", "5", "--title", "F3 0.9", "--body-file", str(body)])

    seen = capsys.readouterr()
    assert code != 0
    assert fake_gh.calls == []
    assert "0.9" in seen.err
    assert "0.8" in seen.err
