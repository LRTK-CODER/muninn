from pathlib import Path

import pytest

from devgates.post import PostRefusedError, UnsourcedNumbersError, post
from gates.fake_gh import FakeGh


def test_post_returns_what_gh_printed_when_every_number_is_sourced(
    tmp_path: Path, fake_gh: FakeGh
) -> None:
    body = tmp_path / "comment.md"
    body.write_text("F3 0.221\n")
    read = tmp_path / "read.txt"
    read.write_text("F3 0.221\n")
    fake_gh.reply("issue", "comment", stdout="https://github.com/o/r/issues/1#c\n")
    arguments = ["issue", "comment", "1", "--body-file", str(body)]

    assert post(arguments, [read]) == "https://github.com/o/r/issues/1#c\n"
    assert fake_gh.calls == [arguments]


def test_post_raises_with_the_unsourced_numbers_and_does_not_call_gh(
    tmp_path: Path, fake_gh: FakeGh
) -> None:
    body = tmp_path / "comment.md"
    body.write_text("heading\nF3 0.232 and 3 of 15\n")
    read = tmp_path / "read.txt"
    read.write_text("F3 0.221 and 3/15\n")

    with pytest.raises(UnsourcedNumbersError) as refused:
        post(["issue", "comment", "1", "--body-file", str(body)], [read])

    assert [(found.number.text, found.line) for found in refused.value.unsourced] == [("0.232", 2)]
    assert "0.232" in str(refused.value)
    assert fake_gh.calls == []


def test_post_raises_a_refusal_for_a_body_that_is_not_a_file(fake_gh: FakeGh) -> None:
    with pytest.raises(PostRefusedError, match="--body-file"):
        post(["issue", "comment", "1", "--body", "F3 0.9"], [])

    assert fake_gh.calls == []


def test_an_unsourced_number_is_a_refusal(tmp_path: Path) -> None:
    body = tmp_path / "comment.md"
    body.write_text("F3 0.9\n")

    with pytest.raises(PostRefusedError):
        post(["issue", "comment", "1", "--body-file", str(body)], [])
