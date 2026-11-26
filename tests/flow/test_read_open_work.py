import json
from pathlib import Path

from audit_fixtures import (
    ADMIN_REFS,
    ROUTER_REFS,
    ledger_unit,
    needs_validation_record,
    write_output,
)
from muninn.core.audit import OpenFingerprint, OpenUnit
from muninn.flow.audit_check import read_open_work


def folder(
    tmp_path: Path,
    units: list[dict[str, object]],
    records: list[dict[str, object]],
    *,
    architecture: bool = True,
) -> Path:
    path = write_output(tmp_path / "out", ledger=json.dumps(units), records=records)
    if architecture:
        (path / "architecture.md").write_text("# Architecture\n", encoding="utf-8")
    return path


def test_a_folder_with_everything_done_has_no_open_work(tmp_path: Path) -> None:
    units = [ledger_unit("u1", ROUTER_REFS, ("fp-a",))]

    work = read_open_work(folder(tmp_path, units, [needs_validation_record("fp-a")]))

    assert not work


def test_an_empty_folder_misses_the_architecture_and_the_units(tmp_path: Path) -> None:
    work = read_open_work(tmp_path)

    assert work.missing == ("architecture.md", "coverage units")
    assert (work.units, work.fingerprints) == ((), ())


def test_the_missing_architecture_file_is_open_work(tmp_path: Path) -> None:
    units = [ledger_unit("u1", ROUTER_REFS, ("fp-a",))]

    work = read_open_work(
        folder(tmp_path, units, [needs_validation_record("fp-a")], architecture=False)
    )

    assert work.missing == ("architecture.md",)


def test_an_architecture_that_is_not_a_regular_file_is_open_work(tmp_path: Path) -> None:
    units = [ledger_unit("u1", ROUTER_REFS, ("fp-a",))]
    path = folder(tmp_path, units, [needs_validation_record("fp-a")], architecture=False)
    (path / "architecture.md").mkdir()

    assert read_open_work(path).missing == ("architecture.md",)

    (path / "architecture.md").rmdir()
    target = tmp_path / "elsewhere.md"
    target.write_text("# Architecture\n", encoding="utf-8")
    (path / "architecture.md").symlink_to(target)

    assert read_open_work(path).missing == ("architecture.md",)


def test_planned_units_and_unrecorded_fingerprints_are_read_from_the_files(tmp_path: Path) -> None:
    units = [
        ledger_unit("u1", ROUTER_REFS, ("fp-a", "fp-b")),
        ledger_unit("u2", ADMIN_REFS),
    ]

    work = read_open_work(folder(tmp_path, units, [needs_validation_record("fp-a")]))

    assert work.units == (OpenUnit(name="u2", status="planned", agent_id=None),)
    assert work.fingerprints == (OpenFingerprint(fingerprint="fp-b", unit="u1"),)
    assert work.missing == ()


def test_an_absent_findings_file_counts_as_no_records(tmp_path: Path) -> None:
    units = [ledger_unit("u1", ROUTER_REFS, ("fp-a",))]
    path = folder(tmp_path, units, [])
    (path / "findings.json").unlink()

    work = read_open_work(path)

    assert work.fingerprints == (OpenFingerprint(fingerprint="fp-a", unit="u1"),)


def test_a_ledger_that_is_absent_or_empty_has_no_unit(tmp_path: Path) -> None:
    path = folder(tmp_path, [], [])
    assert read_open_work(path).missing == ("coverage units",)

    (path / "coverage-ledger.json").unlink()
    assert read_open_work(path).missing == ("coverage units",)


def test_a_ledger_that_is_not_json_counts_as_no_unit(tmp_path: Path) -> None:
    path = folder(tmp_path, [], [])
    (path / "coverage-ledger.json").write_text("{not json", encoding="utf-8")

    assert read_open_work(path).missing == ("coverage units",)


def test_a_findings_file_that_is_not_json_counts_as_no_records(tmp_path: Path) -> None:
    units = [ledger_unit("u1", ROUTER_REFS, ("fp-a",))]
    path = folder(tmp_path, units, [])
    (path / "findings.json").write_text("{not json", encoding="utf-8")

    assert read_open_work(path).fingerprints == (OpenFingerprint(fingerprint="fp-a", unit="u1"),)
