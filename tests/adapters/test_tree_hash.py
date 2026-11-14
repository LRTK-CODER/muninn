import hashlib
import struct
from pathlib import Path

from muninn.adapters.source_snapshot import tree_sha256


def record(kind: bytes, path: str, content: bytes) -> bytes:
    encoded = path.encode()
    return kind + struct.pack(">Q", len(encoded)) + encoded + hashlib.sha256(content).digest()


def test_hash_matches_the_record_layout_that_oml_writes(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_bytes(b"first")
    (tmp_path / "z.txt").write_bytes(b"last")
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "b.txt").write_bytes(b"inside")
    (tmp_path / "link").symlink_to("a.txt")

    expected = hashlib.sha256()
    for part in (
        record(b"F", "a.txt", b"first"),
        record(b"L", "link", b"a.txt"),
        record(b"F", "z.txt", b"last"),
        record(b"F", "d/b.txt", b"inside"),
    ):
        expected.update(part)

    assert tree_sha256(tmp_path) == expected.hexdigest()


def test_a_symlink_hashes_its_target_text_not_the_file_it_points_to(tmp_path: Path) -> None:
    (tmp_path / "real.txt").write_text("same")
    (tmp_path / "link").symlink_to("real.txt")
    first = tree_sha256(tmp_path)

    (tmp_path / "link").unlink()
    (tmp_path / "link").symlink_to("missing.txt")

    assert tree_sha256(tmp_path) != first


def test_only_the_top_level_git_folder_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "app.txt").write_text("x")
    plain = tree_sha256(tmp_path)

    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").write_text("ref")
    assert tree_sha256(tmp_path) == plain

    (tmp_path / "vendor" / ".git").mkdir(parents=True)
    (tmp_path / "vendor" / ".git" / "HEAD").write_text("ref")
    assert tree_sha256(tmp_path) != plain


def test_operating_system_metadata_files_and_empty_folders_do_not_count(tmp_path: Path) -> None:
    (tmp_path / "app.txt").write_text("x")
    plain = tree_sha256(tmp_path)

    (tmp_path / ".DS_Store").write_bytes(b"junk")
    (tmp_path / "Thumbs.db").write_bytes(b"junk")
    (tmp_path / "empty").mkdir()
    (tmp_path / "._app.txt").write_bytes(b"\x00\x05\x16\x07 apple double")

    assert tree_sha256(tmp_path) == plain


def test_a_dotunderscore_file_without_the_apple_header_is_source(tmp_path: Path) -> None:
    (tmp_path / "app.txt").write_text("x")
    plain = tree_sha256(tmp_path)

    (tmp_path / "._Evil.java").write_text("class Evil {}")

    assert tree_sha256(tmp_path) != plain
