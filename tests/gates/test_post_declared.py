import inspect
from pathlib import Path

import pytest

from devgates.post import PostRefusedError, UnsourcedNumbersError, check, main, post
from gates.fake_gh import FakeGh

RULE = "pass when F3 improves by 0.03 and precision stays above 62%\n"


def write(folder: Path, name: str, text: str) -> Path:
    path = folder / name
    path.write_text(text)
    return path


def test_a_declared_text_sources_the_numbers_of_the_body(
    tmp_path: Path,
) -> None:
    body = write(tmp_path, "rule.md", RULE)

    checked = check(
        ["issue", "comment", "317", "--body-file", str(body)], [], declared={"rule": RULE}
    )

    assert [
        (found.number.text, found.origin.source) for found in checked.findings if found.origin
    ] == [
        ("0.03", "rule"),
        ("62%", "rule"),
    ]


def test_the_same_body_without_a_declared_text_is_refused(tmp_path: Path) -> None:
    body = write(tmp_path, "rule.md", RULE)

    with pytest.raises(UnsourcedNumbersError) as refused:
        check(["issue", "comment", "317", "--body-file", str(body)], [])

    assert sorted(found.number.text for found in refused.value.unsourced) == ["0.03", "62%"]


def test_a_declared_text_does_not_source_a_number_it_does_not_hold(tmp_path: Path) -> None:
    body = write(tmp_path, "rule.md", RULE + "and 0.9\n")

    with pytest.raises(UnsourcedNumbersError) as refused:
        check(["issue", "comment", "317", "--body-file", str(body)], [], declared={"rule": RULE})

    assert [found.number.text for found in refused.value.unsourced] == ["0.9"]


def test_post_calls_gh_when_a_declared_text_holds_every_number(
    tmp_path: Path, fake_gh: FakeGh
) -> None:
    body = write(tmp_path, "rule.md", RULE)
    fake_gh.reply("issue", "comment", stdout="https://github.com/o/r/issues/317#c\n")
    arguments = ["issue", "comment", "317", "--body-file", str(body)]

    printed = post(arguments, [], declared={"rule": RULE})

    assert printed == "https://github.com/o/r/issues/317#c\n"
    assert fake_gh.calls == [arguments]


def test_declared_texts_and_source_files_are_used_together(tmp_path: Path) -> None:
    body = write(tmp_path, "body.md", "rule 0.03 and found 3 of 15\n")
    read = write(tmp_path, "read.txt", "found 3/15\n")

    checked = check(
        ["issue", "comment", "317", "--body-file", str(body)],
        [read],
        declared={"rule": "F3 0.03\n"},
    )

    assert {found.origin.source for found in checked.findings if found.origin} == {
        "rule",
        str(read),
    }


def test_a_source_that_is_the_body_file_is_still_refused_with_a_declared_text(
    tmp_path: Path,
) -> None:
    body = write(tmp_path, "rule.md", RULE)

    with pytest.raises(PostRefusedError, match="body file itself"):
        check(
            ["issue", "comment", "317", "--body-file", str(body)],
            [body],
            declared={"rule": RULE},
        )


def test_the_command_line_has_no_option_for_declared_texts(
    tmp_path: Path, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    body = write(tmp_path, "rule.md", RULE)
    fake_gh.reply("issue", "comment")

    code = main(["--declared", "rule", "--", "issue", "comment", "1", "--body-file", str(body)])

    assert code == 2
    assert fake_gh.calls == []
    assert "usage" in capsys.readouterr().err


def test_check_and_post_take_declared_texts() -> None:
    assert "declared" in inspect.signature(check).parameters
    assert "declared" in inspect.signature(post).parameters
