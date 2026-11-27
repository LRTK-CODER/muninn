import json
import os
from pathlib import Path

import pytest

from devgates import review
from devgates.merge_git import merge_base, patch_id_outside_documents
from devgates.merge_records import read_reviews
from gates.fake_codex import FakeCodex
from gates.test_merge_repo import Repo, git_in, lines

USAGE_LIMIT = "You've hit your usage limit. Try again later."
MODEL_REFUSED = "The 'gpt-6.2-sol' model is not supported when using Codex with a ChatGPT account"


@pytest.fixture(autouse=True)
def no_real_login(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    accounts = tmp_path / "orca-accounts"
    accounts.mkdir()
    monkeypatch.setenv(review.ACCOUNTS_VARIABLE, str(accounts))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv(review.PROGRAM_VARIABLE, raising=False)
    return accounts


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    made = Repo(tmp_path / "repository")
    made.branch("feat/thing")
    made.commit("feat: thing", {"src/muninn/flows/a/flow.yaml": lines(30)})
    monkeypatch.chdir(made.path)
    return made


def use_fake(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stdout: str = "", exit_code: int = 0
) -> FakeCodex:
    fake = FakeCodex(tmp_path / "fake-codex").install(stdout=stdout, exit_code=exit_code)
    monkeypatch.setenv(review.PROGRAM_VARIABLE, str(fake.program))
    return fake


def test_a_review_that_printed_and_exited_zero_is_written_as_reviewed(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = use_fake(tmp_path, monkeypatch, stdout="OpenAI Codex v0.167.0\nNo findings.\n")

    code = review.main([])

    [record] = read_reviews("feat/thing")
    assert code == 0
    assert fake.calls[0].arguments == [
        "exec",
        "-m",
        "gpt-6.2-sol",
        "-s",
        "read-only",
        "review",
        "--base",
        "main",
    ]
    assert record.outcome == "reviewed"
    assert record.head == repo.head
    assert record.first_line == "OpenAI Codex v0.167.0"
    assert record.exit_code == 0
    base = merge_base(repo.path, "main", repo.head)
    assert record.patch_id == patch_id_outside_documents(repo.path, base, repo.head) != ""


def test_the_full_output_is_saved_beside_the_record(
    repo: Repo, tmp_path: Path, gates_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_fake(tmp_path, monkeypatch, stdout="OpenAI Codex v0.167.0\nNo findings.\n")

    review.main([])

    saved = (gates_home / "reviews" / "feat__thing" / "1.txt").read_text()
    assert "No findings." in saved


def test_a_usage_limit_exit_is_written_as_usage_limit_with_the_last_lines(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_fake(tmp_path, monkeypatch, stdout=f"OpenAI Codex v0.167.0\n{USAGE_LIMIT}\n", exit_code=1)

    code = review.main([])

    [record] = read_reviews("feat/thing")
    assert code != 0
    assert record.outcome == "usage_limit"
    assert USAGE_LIMIT in record.reason
    assert record.exit_code == 1


def test_the_words_usage_limit_are_found_in_any_case(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_fake(tmp_path, monkeypatch, stdout="Usage Limit reached\n", exit_code=1)

    review.main([])

    assert read_reviews("feat/thing")[0].outcome == "usage_limit"


def test_a_refused_model_is_written_as_failed_and_never_as_a_usage_limit(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_fake(tmp_path, monkeypatch, stdout=f"OpenAI Codex v0.147.0\n{MODEL_REFUSED}\n", exit_code=1)

    code = review.main([])

    [record] = read_reviews("feat/thing")
    assert code != 0
    assert record.outcome == "failed"
    assert MODEL_REFUSED in record.reason


def test_an_exit_zero_that_printed_nothing_is_failed(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_fake(tmp_path, monkeypatch, stdout="", exit_code=0)

    review.main([])

    assert read_reviews("feat/thing")[0].outcome == "failed"


def test_a_program_that_cannot_start_is_failed(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(review.PROGRAM_VARIABLE, "/no/such/codex")

    assert review.main([]) != 0
    [record] = read_reviews("feat/thing")
    assert record.outcome == "failed"
    assert "/no/such/codex" in record.reason


def test_each_run_writes_the_next_numbered_record(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_fake(tmp_path, monkeypatch, stdout="a review\n")

    review.main([])
    repo.commit("feat: more", {"src/muninn/core/b.py": lines(5)})
    review.main([])

    first, second = read_reviews("feat/thing")
    assert (first.number, second.number) == (1, 2)
    assert first.head != second.head
    assert first.patch_id != second.patch_id


def test_a_document_commit_leaves_the_patch_id_of_the_next_review_the_same(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_fake(tmp_path, monkeypatch, stdout="a review\n")

    review.main([])
    repo.commit("docs: note", {"docs/note.md": lines(40), "NOTES.md": "x\n"})
    review.main([])

    first, second = read_reviews("feat/thing")
    assert first.patch_id == second.patch_id


def test_a_dirty_worktree_is_refused_and_codex_is_not_run(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = use_fake(tmp_path, monkeypatch, stdout="a review\n")
    (repo.path / "src" / "muninn" / "flows" / "a" / "flow.yaml").write_text("changed\n")

    assert review.main([]) != 0
    assert fake.calls == []
    assert "uncommitted" in capsys.readouterr().err
    assert read_reviews("feat/thing") == ()


def test_the_base_branch_itself_is_refused(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = use_fake(tmp_path, monkeypatch, stdout="a review\n")
    repo.checkout("main")

    assert review.main([]) != 0
    assert fake.calls == []


def test_the_base_option_reaches_codex(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = use_fake(tmp_path, monkeypatch, stdout="a review\n")

    review.main(["--base", "main"])

    assert fake.calls[0].arguments[-2:] == ["--base", "main"]


def test_codex_home_is_the_home_of_the_newest_orca_login(
    repo: Repo, tmp_path: Path, no_real_login: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    older = no_real_login / "old" / "home"
    newer = no_real_login / "new" / "home"
    for home, modified in ((older, 1_000), (newer, 2_000)):
        home.mkdir(parents=True)
        (home / "auth.json").write_text("{}")
        os.utime(home / "auth.json", (modified, modified))
    fake = use_fake(tmp_path, monkeypatch, stdout="a review\n")

    review.main([])

    assert fake.calls[0].codex_home == str(newer)


def test_the_newest_release_under_the_orca_home_is_the_program_when_none_is_named(
    repo: Repo, no_real_login: Path
) -> None:
    home = no_real_login / "account" / "home"
    home.mkdir(parents=True)
    (home / "auth.json").write_text("{}")
    releases = home / "packages" / "standalone" / "releases"
    for version in ("0.147.0", "0.167.0", "0.99.0"):
        FakeCodex(releases / f"{version}-aarch64-apple-darwin" / "bin").install(
            stdout=f"OpenAI Codex v{version}\nreview\n"
        )

    code = review.main([])

    [record] = read_reviews("feat/thing")
    assert code == 0
    assert record.first_line == "OpenAI Codex v0.167.0", "0.167.0 outranks 0.99.0 and 0.147.0"


def test_a_named_program_outranks_the_releases(
    repo: Repo, tmp_path: Path, no_real_login: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = no_real_login / "account" / "home"
    home.mkdir(parents=True)
    (home / "auth.json").write_text("{}")
    FakeCodex(home / "packages" / "standalone" / "releases" / "0.167.0-x" / "bin").install(
        stdout="from the release\n"
    )
    use_fake(tmp_path, monkeypatch, stdout="from the named program\n")

    review.main([])

    assert read_reviews("feat/thing")[0].first_line == "from the named program"


def test_the_record_is_plain_json(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gates_home: Path
) -> None:
    use_fake(tmp_path, monkeypatch, stdout="a review\n")

    review.main([])

    raw = json.loads((gates_home / "reviews" / "feat__thing" / "1.json").read_text())
    assert {"head", "patch_id", "at", "exit_code", "first_line", "outcome", "reason"} <= set(raw)


def test_the_patch_id_is_read_from_the_base_that_origin_has_now(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_fake(tmp_path, monkeypatch, stdout="a review\n")
    origin = tmp_path / "origin.git"
    git_in(tmp_path, "init", "--quiet", "--bare", str(origin))
    repo.git("remote", "add", "origin", str(origin))
    feature = repo.head
    repo.checkout("main")
    older_main = repo.head
    repo.git("push", "--quiet", "origin", "main")
    repo.commit("chore: newer main", {"src/other.py": lines(5)})
    newer_main = repo.head
    repo.git("push", "--quiet", "origin", "main")
    repo.git("update-ref", "refs/remotes/origin/main", older_main)
    repo.checkout("feat/thing")
    repo.git("rebase", "--quiet", newer_main)
    assert repo.head != feature, "the branch now holds the newer main"

    review.main([])

    [record] = read_reviews("feat/thing")
    assert record.patch_id == patch_id_outside_documents(repo.path, newer_main, repo.head)
