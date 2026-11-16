import shutil
from pathlib import Path
from typing import Any

import pytest

from benchmark_support import (
    PINNED_HASH,
    case_for,
    commit_all,
    make_repository,
    vulnerability_case,
)
from benchmarks.scoring.answers import AnswerFile, Case
from benchmarks.scoring.sources import (
    SourceFetchError,
    fetch_source,
    fetch_vulnerability_source,
    sources_dir,
)
from benchmarks.scoring.vulnerabilities import VulnerabilityCase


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


def test_a_verified_kept_tree_is_used_without_reaching_the_repository(
    tmp_path: Path, fakeshop_raw: dict[str, Any]
) -> None:
    repository, commit = make_repository(tmp_path, "services/shop")
    case = case_for(fakeshop_raw, repository, commit, path="services/shop")
    home = tmp_path / "home"
    first = fetch_source(case, home)
    shutil.rmtree(repository)

    assert fetch_source(case, home) == first


def test_a_tree_installed_by_another_fetcher_first_is_reused(
    tmp_path: Path, fakeshop_raw: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, commit = make_repository(tmp_path, "services/shop")
    case = case_for(fakeshop_raw, repository, commit, path="services/shop")
    home = tmp_path / "home"
    first = fetch_source(case, home)
    monkeypatch.setattr("benchmarks.scoring.sources._kept_tree", lambda _case, _home: None)

    assert fetch_source(case, home) == first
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


def pinned_vulnerability_case(repository: Path | None, commit: str | None) -> VulnerabilityCase:
    case = vulnerability_case(case_id="shop")
    answers = case.answers.model_copy(
        update={"repo_url": None if repository is None else str(repository), "commit_sha": commit}
    )
    return VulnerabilityCase(id="shop", answers=answers)


def test_a_vulnerability_case_is_fetched_from_the_repository_root_at_its_commit(
    tmp_path: Path,
) -> None:
    repository, commit = make_repository(tmp_path, ".")
    home = tmp_path / "home"

    fetched = fetch_vulnerability_source(pinned_vulnerability_case(repository, commit), home)

    assert fetched.content_sha256 == PINNED_HASH
    assert fetched.tree == sources_dir(home) / PINNED_HASH
    assert (fetched.tree / "shop" / "routes.js").is_file()
    assert not (fetched.tree / ".git").exists()


def test_a_vulnerability_source_is_the_commit_it_pins_not_the_latest(tmp_path: Path) -> None:
    repository, commit = make_repository(tmp_path, ".")
    (repository / "main.js").write_text("changed\n")
    commit_all(repository)

    fetched = fetch_vulnerability_source(
        pinned_vulnerability_case(repository, commit), tmp_path / "home"
    )

    assert fetched.content_sha256 == PINNED_HASH
    assert "changed" not in (fetched.tree / "main.js").read_text()


def test_fetching_a_vulnerability_source_again_keeps_one_tree(tmp_path: Path) -> None:
    repository, commit = make_repository(tmp_path, ".")
    case = pinned_vulnerability_case(repository, commit)
    home = tmp_path / "home"

    first = fetch_vulnerability_source(case, home)
    second = fetch_vulnerability_source(case, home)

    assert second == first
    assert [path.name for path in sources_dir(home).iterdir()] == [PINNED_HASH]


def test_a_vulnerability_case_without_a_repository_or_commit_cannot_be_fetched(
    tmp_path: Path,
) -> None:
    repository, commit = make_repository(tmp_path, ".")

    for case in (
        pinned_vulnerability_case(None, None),
        pinned_vulnerability_case(repository, None),
        pinned_vulnerability_case(None, commit),
    ):
        with pytest.raises(SourceFetchError, match="no repository and commit"):
            fetch_vulnerability_source(case, tmp_path / "home")


def test_a_vulnerability_commit_the_repository_does_not_have_is_refused(tmp_path: Path) -> None:
    repository, _ = make_repository(tmp_path, ".")

    with pytest.raises(SourceFetchError, match="git checkout failed"):
        fetch_vulnerability_source(
            pinned_vulnerability_case(repository, "f" * 40), tmp_path / "home"
        )
