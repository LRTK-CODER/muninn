from pathlib import Path

import pytest

from devgates.post import main
from gates.fake_gh import FakeGh


def write(folder: Path, name: str, text: str) -> str:
    path = folder / name
    path.write_text(text)
    return str(path)


def test_a_body_file_given_as_dash_f_equals_is_read_as_gh_reads_it(
    tmp_path: Path, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    body = write(tmp_path, "body.md", "F3 0.9\n")
    fake_gh.reply("issue", "comment")

    code = main(["--", "issue", "comment", "1", f"-F={body}"])

    seen = capsys.readouterr()
    assert code != 0
    assert fake_gh.calls == []
    assert "0.9" in seen.err, "the file the gate reads is the file gh reads, not a file named =body"
    assert "does not exist" not in seen.err


def test_a_body_file_given_as_dash_f_equals_passes_when_it_is_sourced(
    tmp_path: Path, fake_gh: FakeGh
) -> None:
    body = write(tmp_path, "body.md", "F3 0.221\n")
    read = write(tmp_path, "read.txt", "F3 0.221\n")
    fake_gh.reply("issue", "comment")
    arguments = ["issue", "comment", "1", f"-F={body}"]

    assert main(["--source", read, "--", *arguments]) == 0
    assert fake_gh.calls == [arguments]


@pytest.mark.parametrize("form", ["-t=F3 0.9", "-tF3 0.9", "--title=F3 0.9"])
def test_a_title_in_each_short_and_long_form_is_checked(
    form: str, tmp_path: Path, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    body = write(tmp_path, "body.md", "nothing\n")
    fake_gh.reply("pr", "create")

    code = main(["--", "pr", "create", form, "--body-file", body])

    assert code != 0
    assert fake_gh.calls == []
    assert "0.9" in capsys.readouterr().err


@pytest.mark.parametrize(
    "cluster",
    [["-cF", "unchecked.md"], ["-cFunchecked.md"], ["-ac"], ["-rF", "unchecked.md"]],
    ids=["cF", "cF-attached", "ac", "rF"],
)
def test_a_cluster_of_short_flags_is_refused_and_never_guessed(
    cluster: list[str], tmp_path: Path, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path, "unchecked.md", "F3 0.9\n")
    checked = write(tmp_path, "checked.md", "nothing\n")
    fake_gh.reply("pr", "review")

    code = main(["--", "pr", "review", "12", *cluster, "--body-file", checked])

    seen = capsys.readouterr()
    assert code != 0
    assert fake_gh.calls == [], "gh would read the body from the cluster, which the gate did not"
    assert cluster[0] in seen.err
    assert "--body-file <file>" in seen.err


def test_a_short_flag_the_gate_does_not_know_is_refused(
    tmp_path: Path, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    body = write(tmp_path, "body.md", "nothing\n")
    fake_gh.reply("issue", "comment")

    code = main(["--", "issue", "comment", "1", "-Z", "--body-file", body])

    assert code != 0
    assert fake_gh.calls == []
    assert "-Z" in capsys.readouterr().err


def test_a_value_that_looks_like_a_flag_is_the_value_of_the_flag_before_it(
    tmp_path: Path, fake_gh: FakeGh
) -> None:
    body = write(tmp_path, "body.md", "nothing\n")
    fake_gh.reply("pr", "create")
    arguments = ["pr", "create", "--title", "t", "-l", "-F", "--body-file", body]

    assert main(["--", *arguments]) == 0
    assert fake_gh.calls == [arguments]


@pytest.mark.parametrize(
    "forms",
    [
        [["-a", "@me"], ["-B", "main"], ["-d"]],
        [["-a@me"], ["-Bmain"], ["-H", "feat/x"]],
        [["-r", "someone"], ["-m", "M"], ["-p", "P"]],
    ],
    ids=["spaced", "attached", "other"],
)
def test_the_short_flags_of_pr_create_that_the_check_does_not_need_are_let_through(
    forms: list[list[str]], tmp_path: Path, fake_gh: FakeGh
) -> None:
    body = write(tmp_path, "body.md", "nothing\n")
    fake_gh.reply("pr", "create")
    arguments = ["pr", "create", "-t", "t", *[word for form in forms for word in form], "-F", body]

    assert main(["--", *arguments]) == 0
    assert fake_gh.calls == [arguments]
