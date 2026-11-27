from pathlib import Path

import pytest

from devgates.post import PostRefusedError, main, post
from gates.fake_gh import FakeGh

POSTING = [
    ["issue", "create", "--title", "A title"],
    ["issue", "comment", "315"],
    ["issue", "edit", "315"],
    ["pr", "create", "--title", "feat: a thing"],
    ["pr", "comment", "12"],
    ["pr", "edit", "12"],
    ["pr", "review", "12", "--approve"],
]

NOT_POSTING = [
    ["pr", "merge", "5", "--squash"],
    ["pr", "close", "5"],
    ["pr", "reopen", "5"],
    ["pr", "ready", "5"],
    ["issue", "close", "5"],
    ["issue", "delete", "5"],
    ["issue", "new", "--title", "t"],
    ["pr", "new", "--title", "t"],
    ["api", "repos/o/r/issues/1/comments", "--input"],
    ["release", "create", "v1"],
    ["repo", "edit"],
    ["repo", "delete", "o/r"],
    ["issue"],
    ["pr"],
    ["comment"],
]


def _body(tmp_path: Path) -> str:
    path = tmp_path / "body.md"
    path.write_text("nothing to source\n")
    return str(path)


@pytest.mark.parametrize("command", POSTING, ids=[" ".join(command[:2]) for command in POSTING])
def test_each_posting_command_is_let_through(
    command: list[str], tmp_path: Path, fake_gh: FakeGh
) -> None:
    fake_gh.reply(*command[:2])
    arguments = [*command, "--body-file", _body(tmp_path)]

    assert main(["--", *arguments]) == 0
    assert fake_gh.calls == [arguments]


@pytest.mark.parametrize("command", NOT_POSTING, ids=[" ".join(command) for command in NOT_POSTING])
def test_a_gh_command_that_does_not_post_is_refused_and_gh_is_not_called(
    command: list[str], tmp_path: Path, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_gh.reply(*command[:1])
    fake_gh.reply(*command[:2])

    code = main(["--", *command, "--body-file", _body(tmp_path)])

    seen = capsys.readouterr()
    assert code != 0
    assert fake_gh.calls == [], "a command that does not post must not reach gh"
    assert "devgates.merge" in seen.err, "the refusal must say where a merge goes"
    assert seen.out == ""


def test_a_merge_with_a_body_file_does_not_get_around_the_merge_gate(
    tmp_path: Path, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_gh.reply("pr", "merge")

    code = main(["--", "pr", "merge", "5", "--squash", "--body-file", _body(tmp_path)])

    assert code != 0
    assert fake_gh.calls == []
    assert "python -m devgates.merge" in capsys.readouterr().err


def test_post_refuses_a_command_that_does_not_post(tmp_path: Path, fake_gh: FakeGh) -> None:
    fake_gh.reply("pr", "merge")

    with pytest.raises(PostRefusedError, match=r"devgates\.merge"):
        post(["pr", "merge", "5", "--body-file", _body(tmp_path)], [])

    assert fake_gh.calls == []


def test_gh_api_is_refused_with_a_body_file_and_with_fields(
    tmp_path: Path, fake_gh: FakeGh
) -> None:
    body = tmp_path / "body.json"
    body.write_text("{}\n")
    fake_gh.reply("api")

    assert main(["--", "api", "repos/o/r/issues/1/comments", "--input", str(body)]) != 0
    assert main(["--", "api", "repos/o/r/issues/1/comments", "-F", f"body=@{body}"]) != 0
    assert main(["--", "api", "repos/o/r/issues/1/comments", "-f", "body=F3 0.9"]) != 0
    assert fake_gh.calls == []
