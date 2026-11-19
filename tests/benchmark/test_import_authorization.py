import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest

from benchmarks.scoring.authorization import load_authorization_cases
from benchmarks.scoring.import_authorization import (
    ImportFailedError,
    main,
    read_sources,
    write_exclusive,
)

FAKE = Path(__file__).resolve().parents[1] / "data" / "benchmark" / "dev" / "authorization"
FAKESHOP = FAKE / "fakeshop.json"


def variant() -> str:
    raw = json.loads(FAKESHOP.read_text())
    raw["project"] = "othershop"
    raw["endpoints"][0]["verdict"] = "protected"
    return json.dumps(raw)


@pytest.fixture
def source(tmp_path: Path) -> Path:
    folder = tmp_path / "from"
    folder.mkdir()
    (folder / "fakeshop.json").write_bytes(FAKESHOP.read_bytes())
    (folder / "othershop.json").write_text(variant())
    return folder


def run(source: Path, root: Path, *extra: str) -> int:
    return main(["--from", str(source), "--set", "holdout", "--root", str(root), *extra])


def test_valid_files_are_copied_unchanged_and_reported_by_count_and_hash(
    source: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "benchmarks"

    status = run(source, root)

    printed = capsys.readouterr()
    destination = root / "holdout" / "authorization"
    assert status == 0
    for name in ("fakeshop.json", "othershop.json"):
        assert (destination / name).read_bytes() == (source / name).read_bytes()
    assert sorted(case.id for case in load_authorization_cases(root, "holdout")) == [
        "fakeshop",
        "othershop",
    ]
    assert "Wrote 2 file(s), 8 endpoint(s): 3 vulnerable, 5 protected" in printed.out
    for name in ("fakeshop.json", "othershop.json"):
        assert hashlib.sha256((source / name).read_bytes()).hexdigest() in printed.out
    assert "now returns 2 case(s)" in printed.out
    for hidden in ("fakeshop", "othershop", "products", "DELETE", "routes.js", "Any logged-in"):
        assert hidden not in printed.out + printed.err


def test_one_invalid_file_stops_everything_and_names_only_its_position_and_place(
    source: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = json.loads((source / "othershop.json").read_text())
    raw["endpoints"][1]["method"] = "secretverb"
    (source / "othershop.json").write_text(json.dumps(raw))
    root = tmp_path / "benchmarks"

    status = run(source, root)

    printed = capsys.readouterr()
    assert status != 0
    assert not (root / "holdout" / "authorization").exists()
    assert "second file" in printed.err
    assert "endpoints.1" in printed.err
    for hidden in ("secretverb", "othershop", "fakeshop", "/products", "routes.js"):
        assert hidden not in printed.out + printed.err


def test_a_file_name_that_is_not_a_case_id_is_refused(
    source: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (source / "_bad name.json").write_bytes(FAKESHOP.read_bytes())
    root = tmp_path / "benchmarks"

    status = run(source, root)

    assert status != 0
    assert "case id" in capsys.readouterr().err
    assert not (root / "holdout").exists()


def test_an_existing_destination_file_is_never_overwritten(
    source: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "benchmarks"
    destination = root / "holdout" / "authorization"
    destination.mkdir(parents=True)
    (destination / "othershop.json").write_text("keep me")

    status = run(source, root)

    assert status != 0
    assert "1 destination file(s) already exist" in capsys.readouterr().err
    assert (destination / "othershop.json").read_text() == "keep me"
    assert not (destination / "fakeshop.json").exists()


def test_an_empty_source_folder_exits_with_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()

    status = run(empty, tmp_path / "benchmarks")

    assert status != 0
    assert "no *.json file" in capsys.readouterr().err


MARKER = "leakedmarker"


def _tamper_unexpected_key(raw: dict[str, object]) -> None:
    endpoints = raw["endpoints"]
    assert isinstance(endpoints, list)
    endpoints[1][MARKER] = 1


def _tamper_bad_choice(raw: dict[str, object]) -> None:
    snapshot = raw["snapshot"]
    assert isinstance(snapshot, dict)
    snapshot["kind"] = MARKER


def _tamper_bad_verdict(raw: dict[str, object]) -> None:
    endpoints = raw["endpoints"]
    assert isinstance(endpoints, list)
    endpoints[1]["verdict"] = MARKER


@pytest.mark.parametrize(
    ("tamper", "place", "category"),
    [
        (_tamper_unexpected_key, "endpoints.1", "unexpected key"),
        (_tamper_bad_choice, "snapshot", "union_tag_invalid"),
        (_tamper_bad_verdict, "endpoints.1.verdict", "enum"),
    ],
)
def test_validation_errors_name_the_place_and_kind_but_never_the_files_text(
    source: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    tamper: Callable[[dict[str, object]], None],
    place: str,
    category: str,
) -> None:
    raw = json.loads((source / "othershop.json").read_text())
    tamper(raw)
    (source / "othershop.json").write_text(json.dumps(raw))

    status = run(source, tmp_path / "benchmarks")

    printed = capsys.readouterr()
    assert status != 0
    assert "second file" in printed.err
    assert place in printed.err
    assert category in printed.err
    assert MARKER not in printed.out + printed.err


def test_a_dangling_symlink_at_a_destination_is_not_followed_and_leaves_nothing_behind(
    source: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "benchmarks"
    destination = root / "holdout" / "authorization"
    destination.mkdir(parents=True)
    target = tmp_path / "elsewhere.json"
    (destination / "othershop.json").symlink_to(target)

    status = run(source, root)

    assert status != 0
    assert not target.exists()
    assert not (destination / "fakeshop.json").exists()
    assert "Traceback" not in capsys.readouterr().err


def test_a_destination_that_appears_during_the_write_fails_the_run_and_removes_what_it_wrote(
    source: Path, tmp_path: Path
) -> None:
    destination = tmp_path / "destination"
    destination.mkdir()
    target = tmp_path / "elsewhere.json"
    (destination / "othershop.json").symlink_to(target)
    sources = read_sources(source)

    with pytest.raises(ImportFailedError):
        write_exclusive(destination, sources)

    assert not target.exists()
    assert not (destination / "fakeshop.json").exists()
    assert (destination / "othershop.json").is_symlink()


def test_an_invalid_file_already_in_the_destination_stops_the_import_before_any_write(
    source: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "benchmarks"
    destination = root / "holdout" / "authorization"
    destination.mkdir(parents=True)
    (destination / "brokenfile.json").write_text(f"{{{MARKER}")

    status = run(source, root)

    printed = capsys.readouterr()
    assert status != 0
    assert sorted(path.name for path in destination.iterdir()) == ["brokenfile.json"]
    assert "1 file(s)" in printed.err
    assert "does not load" in printed.err
    for hidden in ("brokenfile", MARKER, "fakeshop", "othershop"):
        assert hidden not in printed.out + printed.err


def test_a_destination_path_that_is_a_regular_file_fails_without_a_traceback_or_a_path(
    source: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "benchmarks"
    destination = root / "holdout" / "authorization"
    destination.parent.mkdir(parents=True)
    destination.write_text("not a folder")

    status = run(source, root)

    captured = capsys.readouterr()
    printed = captured.out + captured.err
    assert status != 0
    assert "Traceback" not in printed
    assert "Error" in captured.err
    for hidden in ("fakeshop", "othershop", str(tmp_path)):
        assert hidden not in printed


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_an_unwritable_destination_folder_fails_without_a_traceback_or_a_path(
    source: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "benchmarks"
    destination = root / "holdout" / "authorization"
    destination.mkdir(parents=True)
    destination.chmod(0o500)
    try:
        status = run(source, root)
    finally:
        destination.chmod(0o700)

    captured = capsys.readouterr()
    printed = captured.out + captured.err
    assert status != 0
    assert "PermissionError" in captured.err
    assert "Traceback" not in printed
    assert list(destination.iterdir()) == []
    for hidden in ("fakeshop", "othershop", str(tmp_path)):
        assert hidden not in printed
