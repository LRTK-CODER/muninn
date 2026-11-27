import os
import subprocess
import sys
from pathlib import Path

import pytest

from devgates.post import main
from gates.fake_gh import FakeGh

READ = (
    "preamble\nfound 51/247  recall 20.6%  precision 59.3%  F3 0.221\ncost $0.16 (subscription)\n"
)
COMMENT = "Result.\n\nfound 51 of 247, F3 0.221.\nThe run cost $0.16.\n"


class Files:
    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def write(self, name: str, text: str) -> str:
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return str(path)


@pytest.fixture
def files(tmp_path: Path) -> Files:
    return Files(tmp_path / "files")


def test_a_post_with_an_unsourced_number_does_not_call_gh_and_names_the_number_and_its_line(
    files: Files, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    body = files.write("comment.md", "Result.\n\nF3 0.232 on the new run.\n")
    read = files.write("read.txt", READ)

    code = main(["--source", read, "--", "issue", "comment", "315", "--body-file", body])

    seen = capsys.readouterr()
    assert code != 0, "a post with an unsourced number must exit with a code other than 0"
    assert fake_gh.calls == [], "gh must not be called when a number has no source"
    assert "0.232" in seen.err
    assert f"{body}:3" in seen.err
    assert "F3 0.232 on the new run." in seen.err
    assert "--source" in seen.err, "the refusal must say how to fix it"
    assert seen.out == ""


def test_a_post_with_every_number_sourced_calls_gh_with_exactly_the_arguments_after_the_dashes(
    files: Files, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    body = files.write("comment.md", COMMENT)
    read = files.write("read.txt", READ)
    fake_gh.reply("issue", "comment", stdout="https://github.com/o/r/issues/315#c1\n")
    arguments = ["issue", "comment", "315", "--body-file", body]

    code = main(["--source", read, "--", *arguments])

    seen = capsys.readouterr()
    assert code == 0
    assert fake_gh.calls == [arguments]
    assert f"51 of 247  <-  {read}:2" in seen.out
    assert f"0.221  <-  {read}:2" in seen.out
    assert f"$0.16  <-  {read}:3" in seen.out
    assert f"{body}:3" in seen.out
    assert f"{body}:4" in seen.out
    assert "https://github.com/o/r/issues/315#c1" in seen.out
    assert seen.err == ""


def test_a_number_is_sourced_by_any_of_several_sources(
    files: Files, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    body = files.write("comment.md", "F3 0.221 and cost $0.16\n")
    first = files.write("first.txt", "F3 0.221\n")
    second = files.write("second.tsv", "x\n$0.16\n")
    fake_gh.reply("issue", "comment")

    code = main(["--source", first, "--source", second, "--", "issue", "comment", "1", "-F", body])

    seen = capsys.readouterr()
    assert code == 0
    assert f"0.221  <-  {first}:1" in seen.out
    assert f"$0.16  <-  {second}:2" in seen.out


def test_a_body_with_no_measured_number_passes_without_a_source(
    files: Files, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    body = files.write("comment.md", "On 2026-11-27 run 20261127-051219-0350 stopped (#313).\n")
    fake_gh.reply("issue", "comment")

    code = main(["--", "issue", "comment", "1", "--body-file", body])

    assert code == 0
    assert fake_gh.calls == [["issue", "comment", "1", "--body-file", body]]
    assert "no measured number" in capsys.readouterr().out


@pytest.mark.parametrize(
    "subcommand",
    [
        ["issue", "comment", "315"],
        ["issue", "create", "--title", "A title"],
        ["pr", "create", "--title", "feat: a thing", "--base", "main"],
        ["pr", "comment", "12"],
        ["pr", "review", "12", "--comment"],
        ["issue", "edit", "315"],
        ["pr", "edit", "12"],
    ],
)
def test_one_pass_through_covers_every_post_of_the_brief(
    subcommand: list[str], files: Files, fake_gh: FakeGh
) -> None:
    body = files.write("body.md", "F3 0.221\n")
    read = files.write("read.txt", "F3 0.221\n")
    fake_gh.reply(*subcommand[:2])
    arguments = [*subcommand, "--body-file", body]

    assert main(["--source", read, "--", *arguments]) == 0
    assert fake_gh.calls == [arguments]


@pytest.mark.parametrize(
    "form",
    [
        lambda path: ["--body-file", path],
        lambda path: [f"--body-file={path}"],
        lambda path: ["-F", path],
        lambda path: [f"-F{path}"],
    ],
    ids=["long", "long-equals", "short", "short-attached"],
)
def test_the_body_file_is_found_in_each_spelling_gh_takes(
    form: object, files: Files, fake_gh: FakeGh
) -> None:
    body = files.write("body.md", "F3 0.9\n")

    code = main(["--", "issue", "comment", "1", *form(body)])  # type: ignore[operator]

    assert code != 0
    assert fake_gh.calls == []


@pytest.mark.parametrize(
    "body_arguments",
    [
        ["--body", "F3 0.221"],
        ["--body=F3 0.221"],
        ["-b", "F3 0.221"],
        ["-bF3 0.221"],
        ["--fill"],
        ["--fill-first"],
        ["--fill-verbose"],
        [],
        ["--body-file", "-"],
    ],
    ids=[
        "body",
        "body-equals",
        "b",
        "b-attached",
        "fill",
        "fill-first",
        "fill-verbose",
        "no-body-file",
        "stdin",
    ],
)
def test_a_call_that_does_not_give_the_body_as_a_file_is_refused(
    body_arguments: list[str], fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["--", "pr", "create", "--title", "t", *body_arguments])

    seen = capsys.readouterr()
    assert code != 0
    assert fake_gh.calls == []
    assert "--body-file" in seen.err, "the refusal must name what to give instead"
    assert seen.out == ""


def test_a_body_given_with_body_next_to_a_body_file_is_refused(
    files: Files, fake_gh: FakeGh
) -> None:
    body = files.write("body.md", "nothing\n")

    code = main(["--", "issue", "comment", "1", "--body-file", body, "--body", "F3 0.9"])

    assert code != 0
    assert fake_gh.calls == []


def test_two_body_files_are_refused(files: Files, fake_gh: FakeGh) -> None:
    first = files.write("a.md", "nothing\n")
    second = files.write("b.md", "F3 0.9\n")

    code = main(["--", "issue", "comment", "1", "--body-file", first, "--body-file", second])

    assert code != 0
    assert fake_gh.calls == []


def test_a_body_file_flag_with_no_file_after_it_is_refused(fake_gh: FakeGh) -> None:
    assert main(["--", "issue", "comment", "1", "--body-file"]) != 0
    assert fake_gh.calls == []


def test_a_body_file_that_does_not_exist_is_refused_by_name(
    files: Files, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = str(files.folder / "nope.md")

    code = main(["--", "issue", "comment", "1", "--body-file", missing])

    assert code != 0
    assert fake_gh.calls == []
    assert missing in capsys.readouterr().err


def test_a_source_that_does_not_exist_is_refused_by_name(
    files: Files, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    body = files.write("comment.md", "nothing\n")
    missing = str(files.folder / "gone.txt")

    code = main(["--source", missing, "--", "issue", "comment", "1", "--body-file", body])

    assert code != 0
    assert fake_gh.calls == []
    assert missing in capsys.readouterr().err


def test_a_source_that_is_the_body_file_itself_is_refused(
    files: Files, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    body = files.write("comment.md", "F3 0.9\n")

    code = main(["--source", body, "--", "issue", "comment", "1", "--body-file", body])

    assert code != 0
    assert fake_gh.calls == []
    assert "body" in capsys.readouterr().err


def test_a_fenced_block_pasted_from_a_source_file_passes_with_that_file_as_its_source(
    files: Files, fake_gh: FakeGh
) -> None:
    table = "| run | F3 |\n|---|---|\n| n169-base | 0.760 |\n| api6-base | 0.705 |\n"
    source = files.write("table.txt", "benchmarks.audit table output\n" + table)
    body = files.write("comment.md", "Result:\n\n```\n" + table + "```\n")
    fake_gh.reply("issue", "comment")
    arguments = ["issue", "comment", "1", "--body-file", body]

    assert main(["--source", source, "--", *arguments]) == 0
    assert fake_gh.calls == [arguments]


def test_the_same_fenced_block_fails_without_that_file(
    files: Files, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    table = "| run | F3 |\n|---|---|\n| n169-base | 0.760 |\n| api6-base | 0.705 |\n"
    body = files.write("comment.md", "Result:\n\n```\n" + table + "```\n")

    code = main(["--", "issue", "comment", "1", "--body-file", body])

    seen = capsys.readouterr()
    assert code != 0
    assert fake_gh.calls == []
    assert "0.760" in seen.err
    assert "0.705" in seen.err


def test_a_number_in_the_title_needs_a_source_as_well(
    files: Files, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    body = files.write("body.md", "nothing\n")

    code = main(["--", "pr", "create", "--title", "feat: F3 0.9", "--body-file", body])

    seen = capsys.readouterr()
    assert code != 0
    assert fake_gh.calls == []
    assert "0.9" in seen.err
    assert "title" in seen.err


def test_a_sourced_number_in_the_title_passes(files: Files, fake_gh: FakeGh) -> None:
    body = files.write("body.md", "nothing\n")
    read = files.write("read.txt", "F3 0.221\n")
    fake_gh.reply("pr", "create")
    arguments = ["pr", "create", "--title=feat: F3 0.221", "--body-file", body]

    assert main(["--source", read, "--", *arguments]) == 0
    assert fake_gh.calls == [arguments]


def test_gh_api_takes_its_body_from_input(files: Files, fake_gh: FakeGh) -> None:
    body = files.write("body.json", '{"body": "F3 0.9"}\n')
    fake_gh.reply("api")

    refused = main(["--", "api", "repos/o/r/issues/1/comments", "--input", body])
    assert refused != 0
    assert fake_gh.calls == []

    read = files.write("read.txt", "F3 0.9\n")
    arguments = ["api", "repos/o/r/issues/1/comments", "--input", body]
    assert main(["--source", read, "--", *arguments]) == 0
    assert fake_gh.calls == [arguments]


def test_gh_api_fields_are_refused_because_they_are_not_a_file(
    files: Files, fake_gh: FakeGh
) -> None:
    body = files.write("body.json", "{}\n")

    assert main(["--", "api", "repos/o/r/issues/1/comments", "-F", f"body=@{body}"]) != 0
    assert main(["--", "api", "repos/o/r/issues/1/comments", "-f", "body=F3 0.9"]) != 0
    assert fake_gh.calls == []


@pytest.mark.parametrize("arguments", [[], ["--source", "x"], ["--source"], ["--bogus", "--"]])
def test_a_call_without_the_gh_arguments_after_the_dashes_is_a_usage_error(
    arguments: list[str], fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(arguments)

    assert code == 2
    assert fake_gh.calls == []
    assert "usage" in capsys.readouterr().err


def test_an_empty_list_of_gh_arguments_is_refused(fake_gh: FakeGh) -> None:
    assert main(["--"]) != 0
    assert fake_gh.calls == []


def test_gh_failing_after_the_check_is_reported_with_a_code_other_than_0(
    files: Files, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    body = files.write("comment.md", "nothing\n")
    fake_gh.reply("issue", "comment", stderr="HTTP 404\n", exit_code=1)

    code = main(["--", "issue", "comment", "1", "--body-file", body])

    assert code != 0
    assert "HTTP 404" in capsys.readouterr().err


def test_relative_paths_are_read_from_the_working_folder(
    files: Files, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch
) -> None:
    files.write("comment.md", "F3 0.221\n")
    files.write("read.txt", "F3 0.221\n")
    fake_gh.reply("issue", "comment")
    monkeypatch.chdir(files.folder)

    assert (
        main(["--source", "read.txt", "--", "issue", "comment", "1", "--body-file", "comment.md"])
        == 0
    )
    assert fake_gh.calls == [["issue", "comment", "1", "--body-file", "comment.md"]]


def test_the_module_runs_as_a_command_and_exits_with_the_code_of_the_check(
    files: Files, fake_gh: FakeGh
) -> None:
    body = files.write("comment.md", "F3 0.232\n")
    read = files.write("read.txt", "F3 0.221\n")
    root = Path(__file__).resolve().parents[2]
    environment = {**os.environ, "PYTHONPATH": str(root)}

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "devgates.post",
            "--source",
            read,
            "--",
            "issue",
            "comment",
            "1",
            "--body-file",
            body,
        ],
        capture_output=True,
        text=True,
        check=False,
        env=environment,
        cwd=files.folder,
    )

    assert result.returncode != 0
    assert "0.232" in result.stderr
    assert fake_gh.calls == []
