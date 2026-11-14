import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from benchmark_support import FAKESHOP_SNAPSHOT, FAKESHOP_SOURCE
from benchmarks.scoring.answers import AnswerFile, Case
from benchmarks.scoring.sources import SourceFetchError, fetch_source, sources_dir

PINNED_HASH = FAKESHOP_SNAPSHOT.removeprefix("content-sha256:")
GIT = shutil.which("git") or "git"


def git(directory: Path, *arguments: str) -> str:
    done = subprocess.run(  # noqa: S603
        [
            GIT,
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *arguments,
        ],
        cwd=directory,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def make_repository(root: Path, subdirectory: str) -> tuple[Path, str]:
    repository = root / "origin"
    repository.mkdir()
    git(repository, "init", "--quiet", "--initial-branch", "trunk")
    shutil.copytree(FAKESHOP_SOURCE, repository / subdirectory, symlinks=True, dirs_exist_ok=True)
    return repository, commit_all(repository)


def commit_all(repository: Path) -> str:
    git(repository, "add", "--all")
    git(repository, "commit", "--quiet", "--message", "fixture")
    return git(repository, "rev-parse", "HEAD")


def case_for(
    fakeshop_raw: dict[str, Any],
    repository: Path,
    commit: str,
    *,
    path: str,
    snapshot: dict[str, str] | None = None,
) -> Case:
    raw = {
        **fakeshop_raw,
        "origin": {"repository": str(repository), "commit": commit, "path": path},
        "snapshot": snapshot or {"kind": "content-sha256", "value": PINNED_HASH},
    }
    return Case(id="fakeshop", answers=AnswerFile.model_validate(raw))


def test_the_pinned_commit_is_fetched_verified_and_kept_under_its_content_hash(
    tmp_path: Path, fakeshop_raw: dict[str, Any]
) -> None:
    repository, commit = make_repository(tmp_path, "services/shop")
    case = case_for(fakeshop_raw, repository, commit, path="services/shop")
    home = tmp_path / "home"

    fetched = fetch_source(case, home)

    assert fetched.content_sha256 == PINNED_HASH
    assert fetched.tree == sources_dir(home) / PINNED_HASH
    assert (fetched.tree / "shop" / "routes.js").read_text().startswith("const requireLogin")
    assert (fetched.tree / "shop" / "current.js").is_symlink()
    assert not (fetched.tree / ".git").exists()
    assert [path.name for path in sources_dir(home).iterdir()] == [PINNED_HASH]


def test_a_source_at_the_repository_root_hashes_without_its_git_folder(
    tmp_path: Path, fakeshop_raw: dict[str, Any]
) -> None:
    repository, commit = make_repository(tmp_path, ".")
    case = case_for(fakeshop_raw, repository, commit, path="")

    assert fetch_source(case, tmp_path / "home").content_sha256 == PINNED_HASH


def test_fetching_again_reuses_the_kept_tree(tmp_path: Path, fakeshop_raw: dict[str, Any]) -> None:
    repository, commit = make_repository(tmp_path, "services/shop")
    case = case_for(fakeshop_raw, repository, commit, path="services/shop")
    home = tmp_path / "home"
    first = fetch_source(case, home)

    second = fetch_source(case, home)

    assert second == first
    assert [path.name for path in sources_dir(home).iterdir()] == [PINNED_HASH]


def test_a_kept_tree_that_was_edited_is_reported_not_trusted(
    tmp_path: Path, fakeshop_raw: dict[str, Any]
) -> None:
    repository, commit = make_repository(tmp_path, "services/shop")
    case = case_for(fakeshop_raw, repository, commit, path="services/shop")
    home = tmp_path / "home"
    kept = fetch_source(case, home).tree
    (kept / "main.js").write_text("edited\n")

    with pytest.raises(SourceFetchError, match="content hash differs"):
        fetch_source(case, home)


def test_a_source_that_does_not_match_the_pinned_hash_is_refused_and_not_kept(
    tmp_path: Path, fakeshop_raw: dict[str, Any]
) -> None:
    repository, _ = make_repository(tmp_path, "services/shop")
    (repository / "services" / "shop" / "shop" / "auth.js").write_text("changed\n")
    commit = commit_all(repository)
    case = case_for(fakeshop_raw, repository, commit, path="services/shop")
    home = tmp_path / "home"

    with pytest.raises(SourceFetchError, match=f"answer pins {PINNED_HASH}"):
        fetch_source(case, home)

    assert list(sources_dir(home).iterdir()) == []


def test_an_answer_pinned_by_commit_returns_the_hash_to_record(
    tmp_path: Path, fakeshop_raw: dict[str, Any]
) -> None:
    repository, commit = make_repository(tmp_path, "services/shop")
    case = case_for(
        fakeshop_raw,
        repository,
        commit,
        path="services/shop",
        snapshot={"kind": "commit", "value": commit},
    )

    assert fetch_source(case, tmp_path / "home").content_sha256 == PINNED_HASH


def test_a_commit_that_the_repository_does_not_have_is_refused(
    tmp_path: Path, fakeshop_raw: dict[str, Any]
) -> None:
    repository, _ = make_repository(tmp_path, "services/shop")
    case = case_for(fakeshop_raw, repository, "f" * 40, path="services/shop")

    with pytest.raises(SourceFetchError, match="git checkout failed"):
        fetch_source(case, tmp_path / "home")


def test_a_path_that_is_missing_or_leaves_the_repository_is_refused(
    tmp_path: Path, fakeshop_raw: dict[str, Any]
) -> None:
    repository, commit = make_repository(tmp_path, "services/shop")

    for path in ("services/other", "../elsewhere", "/etc"):
        case = case_for(fakeshop_raw, repository, commit, path=path)
        with pytest.raises(SourceFetchError):
            fetch_source(case, tmp_path / "home")


def test_an_answer_without_an_origin_cannot_be_fetched(
    tmp_path: Path, fakeshop_raw: dict[str, Any]
) -> None:
    raw = {**fakeshop_raw, "origin": {"repository": None, "commit": None, "path": ""}}
    case = Case(id="fakeshop", answers=AnswerFile.model_validate(raw))

    with pytest.raises(SourceFetchError, match="no repository and commit"):
        fetch_source(case, tmp_path / "home")
