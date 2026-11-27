from pathlib import Path

import pytest

from devgates.post import main
from gates.fake_gh import FakeGh

UNREADABLE = [
    (["pr", "create"], ["-f"]),
    (["pr", "create"], ["--fill"]),
    (["pr", "create"], ["-e"]),
    (["pr", "create"], ["--editor"]),
    (["pr", "create"], ["-w"]),
    (["pr", "create"], ["--web"]),
    (["pr", "create"], ["-T", "template.md"]),
    (["pr", "create"], ["--template", "template.md"]),
    (["pr", "create"], ["--recover", "x"]),
    (["issue", "create"], ["-e"]),
    (["issue", "create"], ["--editor"]),
    (["issue", "create"], ["-T", "bug"]),
    (["issue", "create"], ["--template", "bug"]),
    (["issue", "create"], ["--recover", "x"]),
    (["issue", "comment", "5"], ["-e"]),
    (["issue", "comment", "5"], ["--editor"]),
    (["issue", "comment", "5"], ["-w"]),
    (["issue", "comment", "5"], ["--web"]),
    (["pr", "comment", "5"], ["-e"]),
    (["pr", "comment", "5"], ["-w"]),
]


@pytest.mark.parametrize(
    ("command", "flag"),
    UNREADABLE,
    ids=[" ".join([*command, *flag]) for command, flag in UNREADABLE],
)
def test_a_flag_that_brings_in_text_the_check_cannot_read_is_refused(
    command: list[str],
    flag: list[str],
    tmp_path: Path,
    fake_gh: FakeGh,
    capsys: pytest.CaptureFixture[str],
) -> None:
    body = tmp_path / "body.md"
    body.write_text("nothing to source\n")
    fake_gh.reply(*command[:2])

    code = main(["--", *command, "--title", "t", "--body-file", str(body), *flag])

    seen = capsys.readouterr()
    assert code != 0
    assert fake_gh.calls == [], "text that the check cannot read must not reach gh"
    assert "--body-file" in seen.err
    assert flag[0] in seen.err, "the refusal must name the flag"


def test_the_short_autofill_flag_does_not_bring_in_a_commit_title_after_the_check(
    tmp_path: Path, fake_gh: FakeGh
) -> None:
    body = tmp_path / "body.md"
    body.write_text("nothing to source\n")
    fake_gh.reply("pr", "create")

    assert main(["--", "pr", "create", "-f", "--body-file", str(body)]) != 0
    assert fake_gh.calls == []


@pytest.mark.parametrize(
    "command",
    [
        ["pr", "create", "--draft", "--base", "main", "--head", "feat/x", "-l", "bug", "-r", "a"],
        ["pr", "comment", "5", "--edit-last"],
        ["pr", "review", "5", "--request-changes"],
        ["issue", "create", "-a", "@me", "-l", "bug", "-m", "M"],
    ],
    ids=lambda command: " ".join(command[:2]),
)
def test_the_other_flags_of_the_posting_commands_are_still_let_through(
    command: list[str], tmp_path: Path, fake_gh: FakeGh
) -> None:
    body = tmp_path / "body.md"
    body.write_text("nothing to source\n")
    fake_gh.reply(*command[:2])
    arguments = [*command, "--title", "t", "--body-file", str(body)]

    assert main(["--", *arguments]) == 0
    assert fake_gh.calls == [arguments]
