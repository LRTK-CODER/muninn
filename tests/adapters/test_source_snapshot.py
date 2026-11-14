from pathlib import Path

import pytest

from muninn.adapters.source_snapshot import snapshot_source


def make_source(root: Path, body: str = "print(1)\n") -> Path:
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "app.py").write_text(body)
    (root / "README.md").write_text("hi\n")
    return root


def test_snapshot_copies_the_tree_and_returns_a_content_hash(tmp_path: Path) -> None:
    source = make_source(tmp_path / "src")

    snapshot = snapshot_source(source, tmp_path / "copy")

    assert (tmp_path / "copy" / "pkg" / "app.py").read_text() == "print(1)\n"
    assert snapshot.startswith("content-sha256:")
    assert len(snapshot) == len("content-sha256:") + 64


def test_same_content_in_another_place_gives_the_same_hash(tmp_path: Path) -> None:
    first = snapshot_source(make_source(tmp_path / "a"), tmp_path / "a-copy")
    second = snapshot_source(make_source(tmp_path / "b"), tmp_path / "b-copy")

    assert first == second


def test_changed_content_or_renamed_file_changes_the_hash(tmp_path: Path) -> None:
    base = snapshot_source(make_source(tmp_path / "a"), tmp_path / "a-copy")
    edited = snapshot_source(make_source(tmp_path / "b", "print(2)\n"), tmp_path / "b-copy")
    renamed_source = make_source(tmp_path / "c")
    (renamed_source / "README.md").rename(renamed_source / "NOTES.md")
    renamed = snapshot_source(renamed_source, tmp_path / "c-copy")

    assert len({base, edited, renamed}) == 3


def test_git_metadata_is_left_out_of_the_copy_and_the_hash(tmp_path: Path) -> None:
    plain = make_source(tmp_path / "plain")
    with_git = make_source(tmp_path / "with-git")
    (with_git / ".git").mkdir()
    (with_git / ".git" / "HEAD").write_text("ref: refs/heads/main\n")

    plain_hash = snapshot_source(plain, tmp_path / "plain-copy")
    git_hash = snapshot_source(with_git, tmp_path / "git-copy")

    assert plain_hash == git_hash
    assert not (tmp_path / "git-copy" / ".git").exists()


def test_symlinks_are_copied_as_links_not_followed(tmp_path: Path) -> None:
    source = make_source(tmp_path / "src")
    (source / "outside").symlink_to(tmp_path)

    snapshot_source(source, tmp_path / "copy")

    assert (tmp_path / "copy" / "outside").is_symlink()


def test_an_existing_destination_is_not_overwritten(tmp_path: Path) -> None:
    source = make_source(tmp_path / "src")
    (tmp_path / "copy").mkdir()

    with pytest.raises(FileExistsError):
        snapshot_source(source, tmp_path / "copy")
