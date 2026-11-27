import subprocess
from pathlib import Path

import pytest

from devgates import paths
from devgates.gh import GhError, gh
from gates.fake_gh import FakeGh

GIT_ENVIRONMENT = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
    "PATH": "/usr/bin:/bin",
}


def git(folder: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", *arguments],
        cwd=folder,
        check=True,
        capture_output=True,
        env=GIT_ENVIRONMENT,
    )


def test_gh_returns_what_the_program_printed(fake_gh: FakeGh) -> None:
    fake_gh.reply("pr", "view", stdout='{"state": "OPEN"}')

    assert gh("pr", "view", "7", "--json", "state") == '{"state": "OPEN"}'
    assert fake_gh.calls == [["pr", "view", "7", "--json", "state"]]


def test_gh_raises_with_what_the_program_said_when_it_fails(fake_gh: FakeGh) -> None:
    fake_gh.reply("pr", "merge", stderr="not mergeable\n", exit_code=1)

    with pytest.raises(GhError, match="gh pr merge 7: not mergeable"):
        gh("pr", "merge", "7")


def test_a_call_that_no_reply_covers_fails(fake_gh: FakeGh) -> None:
    with pytest.raises(GhError, match="no reply set for issue comment 1"):
        gh("issue", "comment", "1")


def test_the_gates_keep_their_records_where_the_variable_says(gates_home: Path) -> None:
    assert paths.gates_home() == gates_home


def test_without_the_variable_the_records_live_in_the_main_checkout_even_from_a_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = tmp_path / "repository"
    main.mkdir()
    git(main, "init", "--quiet", "--initial-branch", "main")
    git(main, "commit", "--quiet", "--allow-empty", "--message", "first")
    worktree = tmp_path / "worktree"
    git(main, "worktree", "add", "--quiet", str(worktree), "-b", "other")
    monkeypatch.delenv(paths.HOME_VARIABLE)
    monkeypatch.chdir(worktree)

    assert paths.main_checkout().resolve() == main.resolve()
    assert paths.gates_home().resolve() == (main / ".audit" / "gates").resolve()
