import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from benchmark_support import git
from benchmarks.scoring.import_oml import ImportFailedError, import_cases, main


@pytest.fixture
def oml(tmp_path: Path, fakeshop_raw: dict[str, Any]) -> Path:
    repository = tmp_path / "oml"
    folder = repository / "tests" / "data" / "auth_answers"
    folder.mkdir(parents=True)
    git(repository, "init", "--quiet", "--initial-branch", "trunk")
    (folder / "fakeshop.json").write_bytes(json.dumps(fakeshop_raw, indent="\t").encode() + b"\r\n")
    second = {
        **fakeshop_raw,
        "project": "fakeshop-two",
        "snapshot": {"kind": "commit", "value": "a" * 40},
    }
    (folder / "fakeshop-two.json").write_text(json.dumps(second, indent=4))
    git(repository, "add", "--all")
    git(repository, "commit", "--quiet", "--message", "answers")
    return folder


def oml_commit(folder: Path) -> str:
    return git(folder, "rev-parse", "HEAD")


def test_chosen_files_are_copied_byte_for_byte(oml: Path, tmp_path: Path) -> None:
    root = tmp_path / "benchmarks"

    import_cases(oml, root, "dev", ["fakeshop", "fakeshop-two"])

    for name in ("fakeshop.json", "fakeshop-two.json"):
        assert (root / "dev" / "answers" / name).read_bytes() == (oml / name).read_bytes()


def test_only_the_chosen_files_are_copied(oml: Path, tmp_path: Path) -> None:
    root = tmp_path / "benchmarks"

    import_cases(oml, root, "dev", ["fakeshop"])

    assert [p.name for p in (root / "dev" / "answers").iterdir()] == ["fakeshop.json"]


def test_provenance_records_the_commit_hashes_and_counts(oml: Path, tmp_path: Path) -> None:
    root = tmp_path / "benchmarks"

    import_cases(oml, root, "dev", ["fakeshop", "fakeshop-two"])

    recorded = json.loads((root / "dev" / "PROVENANCE.json").read_text())
    expected_hash = hashlib.sha256((oml / "fakeshop.json").read_bytes()).hexdigest()
    assert recorded["files"]["fakeshop.json"] == {
        "oml_commit": oml_commit(oml),
        "sha256": expected_hash,
        "endpoints": 7,
        "statuses": {
            "authenticated": 2,
            "explicit_public": 1,
            "no_check_found": 2,
            "undecided": 1,
            "unknown": 1,
        },
    }
    assert list(recorded["files"]) == ["fakeshop-two.json", "fakeshop.json"]


def test_a_later_import_adds_to_the_provenance_instead_of_replacing_it(
    oml: Path, tmp_path: Path
) -> None:
    root = tmp_path / "benchmarks"
    import_cases(oml, root, "dev", ["fakeshop"])

    import_cases(oml, root, "dev", ["fakeshop-two"])

    recorded = json.loads((root / "dev" / "PROVENANCE.json").read_text())
    assert list(recorded["files"]) == ["fakeshop-two.json", "fakeshop.json"]


def test_the_command_prints_counts_and_no_endpoint(
    oml: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status = main([str(oml), str(tmp_path / "benchmarks"), "--cases", "fakeshop", "fakeshop-two"])

    printed = capsys.readouterr()
    assert status == 0
    assert "fakeshop: 7 endpoints (authenticated 2," in printed.out
    assert "snapshot content-sha256" in printed.out
    assert "snapshot commit" in printed.out
    assert "Imported 2 file(s), 14 endpoints" in printed.out
    for label in ("/health", "/products", "/admin", "GET", "shop/routes.js", "fixture"):
        assert label not in printed.out + printed.err


def test_a_file_that_breaks_the_format_stops_the_whole_import_without_echoing_it(
    oml: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = json.loads((oml / "fakeshop-two.json").read_text())
    broken["endpoints"][0]["status"] = "secret-label"
    (oml / "fakeshop-two.json").write_text(json.dumps(broken))
    git(oml, "add", "--all")
    git(oml, "commit", "--quiet", "--message", "break")
    root = tmp_path / "benchmarks"

    status = main([str(oml), str(root), "--cases", "fakeshop", "fakeshop-two"])

    printed = capsys.readouterr()
    assert status == 1
    assert "fakeshop-two: does not follow answer format 1" in printed.err
    assert "endpoints.0.status" in printed.err
    assert "secret-label" not in printed.err
    assert not root.exists()


def test_a_different_file_that_is_already_imported_is_not_overwritten(
    oml: Path, tmp_path: Path
) -> None:
    root = tmp_path / "benchmarks"
    answers = root / "dev" / "answers"
    answers.mkdir(parents=True)
    (answers / "fakeshop.json").write_text("{}")

    with pytest.raises(ImportFailedError, match="a different file is already imported"):
        import_cases(oml, root, "dev", ["fakeshop"])

    assert (answers / "fakeshop.json").read_text() == "{}"


def test_importing_the_same_files_again_changes_nothing(oml: Path, tmp_path: Path) -> None:
    root = tmp_path / "benchmarks"
    import_cases(oml, root, "dev", ["fakeshop"])
    before = (root / "dev" / "PROVENANCE.json").read_text()

    import_cases(oml, root, "dev", ["fakeshop"])

    assert (root / "dev" / "PROVENANCE.json").read_text() == before


def test_a_file_with_uncommitted_changes_is_refused(oml: Path, tmp_path: Path) -> None:
    (oml / "fakeshop.json").write_text((oml / "fakeshop.json").read_text() + " ")

    with pytest.raises(ImportFailedError, match="uncommitted changes"):
        import_cases(oml, tmp_path / "benchmarks", "dev", ["fakeshop"])


def test_a_folder_outside_git_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    (folder / "fakeshop.json").write_text("{}")

    with pytest.raises(ImportFailedError, match="not inside a git repository"):
        import_cases(folder, tmp_path / "benchmarks", "dev", ["fakeshop"])


def test_a_missing_case_and_an_unknown_set_are_refused(oml: Path, tmp_path: Path) -> None:
    with pytest.raises(ImportFailedError, match="nope: no such answer file"):
        import_cases(oml, tmp_path / "benchmarks", "dev", ["nope"])
    with pytest.raises(ImportFailedError, match="unknown set"):
        import_cases(oml, tmp_path / "benchmarks", "final", ["fakeshop"])


def test_the_holdout_set_has_its_own_folder_and_provenance(oml: Path, tmp_path: Path) -> None:
    root = tmp_path / "benchmarks"

    import_cases(oml, root, "holdout", ["fakeshop"])

    assert (root / "holdout" / "answers" / "fakeshop.json").is_file()
    assert (root / "holdout" / "PROVENANCE.json").is_file()
    assert not (root / "dev").exists()
