import json
import os
from pathlib import Path

from audit_fixtures import (
    ADMIN_REFS,
    ROUTER_REFS,
    ledger_unit,
    needs_validation_record,
    write_output,
)
from muninn.core.audit import OpenFingerprint, OpenUnit
from muninn.flow.audit_check import read_open_work, read_output_state


def folder(
    tmp_path: Path,
    units: list[dict[str, object]],
    records: list[dict[str, object]],
    *,
    architecture: bool = True,
    report: bool = True,
) -> Path:
    path = write_output(tmp_path / "out", ledger=json.dumps(units), records=records)
    if architecture:
        (path / "architecture.md").write_text("# Architecture\n", encoding="utf-8")
    if report:
        (path / "REPORT.md").write_text("# Report\n", encoding="utf-8")
    return path


def test_a_folder_with_everything_done_has_no_open_work(tmp_path: Path) -> None:
    units = [ledger_unit("u1", ROUTER_REFS, ("fp-a",))]

    work = read_open_work(folder(tmp_path, units, [needs_validation_record("fp-a")]))

    assert not work


def test_an_empty_folder_misses_the_architecture_and_the_units(tmp_path: Path) -> None:
    work = read_open_work(tmp_path)

    assert work.missing == ("architecture.md", "coverage units", "REPORT.md")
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


def test_a_folder_with_no_report_misses_it_after_the_other_missing_things(tmp_path: Path) -> None:
    units = [ledger_unit("u1", ROUTER_REFS, ("fp-a",))]
    path = folder(tmp_path, units, [needs_validation_record("fp-a")], report=False)

    assert read_open_work(path).missing == ("REPORT.md",)

    (path / "architecture.md").unlink()
    assert read_open_work(path).missing == ("architecture.md", "REPORT.md")


def test_a_report_that_is_not_a_regular_file_is_missing(tmp_path: Path) -> None:
    units = [ledger_unit("u1", ROUTER_REFS, ("fp-a",))]
    path = folder(tmp_path, units, [needs_validation_record("fp-a")], report=False)
    (path / "REPORT.md").mkdir()

    assert read_open_work(path).missing == ("REPORT.md",)

    (path / "REPORT.md").rmdir()
    target = tmp_path / "elsewhere.md"
    target.write_text("# Report\n", encoding="utf-8")
    (path / "REPORT.md").symlink_to(target)

    assert read_open_work(path).missing == ("REPORT.md",)


def test_the_stale_flag_of_the_gate_comes_through_when_the_report_is_there(tmp_path: Path) -> None:
    units = [ledger_unit("u1", ROUTER_REFS, ("fp-a",))]
    path = folder(tmp_path, units, [needs_validation_record("fp-a")])

    assert not read_open_work(path)
    assert not read_open_work(path, stale_report=False)
    work = read_open_work(path, stale_report=True)
    assert work.stale_report
    assert work


def test_a_stale_flag_is_dropped_when_the_report_is_missing(tmp_path: Path) -> None:
    units = [ledger_unit("u1", ROUTER_REFS, ("fp-a",))]
    path = folder(tmp_path, units, [needs_validation_record("fp-a")], report=False)

    work = read_open_work(path, stale_report=True)

    assert work.missing == ("REPORT.md",)
    assert not work.stale_report


def set_time(path: Path, nanoseconds: int) -> None:
    os.utime(path, ns=(nanoseconds, nanoseconds))


def test_the_report_stamp_is_the_file_its_modification_time_and_its_size(tmp_path: Path) -> None:
    path = folder(tmp_path, [], [])
    report = path / "REPORT.md"
    set_time(report, 1_700_000_000_123_456_789)

    state = read_output_state(path)

    found = report.stat()
    assert state.report == (found.st_ino, 1_700_000_000_123_456_789, found.st_size)


def test_the_report_stamp_changes_when_the_report_is_replaced_within_one_clock_tick(
    tmp_path: Path,
) -> None:
    path = folder(tmp_path, [], [])
    report = path / "REPORT.md"
    set_time(report, 1_700_000_000_000_000_000)
    before = read_output_state(path)

    replacement = path / "REPORT.md.new"
    replacement.write_bytes(report.read_bytes())
    replacement.replace(report)
    set_time(report, 1_700_000_000_000_000_000)

    after = read_output_state(path)
    assert after.report is not None
    assert before.report is not None
    assert after.report[1:] == before.report[1:]
    assert after.report != before.report


def test_the_report_stamp_changes_when_the_report_is_written_again_with_the_same_bytes(
    tmp_path: Path,
) -> None:
    path = folder(tmp_path, [], [])
    report = path / "REPORT.md"
    set_time(report, 1_700_000_000_000_000_000)
    before = read_output_state(path)

    set_time(report, 1_700_000_001_000_000_000)

    assert read_output_state(path).report != before.report
    assert read_output_state(path).records == before.records


def test_the_report_stamp_does_not_change_when_nothing_is_written(tmp_path: Path) -> None:
    path = folder(tmp_path, [], [])

    assert read_output_state(path) == read_output_state(path)


def test_the_report_stamp_is_none_when_the_report_is_not_a_regular_file(tmp_path: Path) -> None:
    path = folder(tmp_path, [], [], report=False)
    assert read_output_state(path).report is None

    (path / "REPORT.md").mkdir()
    assert read_output_state(path).report is None

    (path / "REPORT.md").rmdir()
    target = tmp_path / "elsewhere.md"
    target.write_text("# Report\n", encoding="utf-8")
    (path / "REPORT.md").symlink_to(target)
    assert read_output_state(path).report is None


def test_the_record_state_follows_findings_and_ledger_and_not_their_order(tmp_path: Path) -> None:
    units = [ledger_unit("u1", ROUTER_REFS, ("fp-a",)), ledger_unit("u2", ADMIN_REFS)]
    records = [needs_validation_record("fp-a"), needs_validation_record("fp-b")]
    path = folder(tmp_path, units, records)
    before = read_output_state(path).records

    write_output(path, ledger=json.dumps(list(reversed(units))), records=list(reversed(records)))
    assert read_output_state(path).records == before

    write_output(path, ledger=json.dumps(units), records=records[:1])
    assert read_output_state(path).records != before


def test_the_record_state_of_an_absent_or_unreadable_file_is_the_marker(tmp_path: Path) -> None:
    units = [ledger_unit("u1", ROUTER_REFS, ("fp-a",))]
    path = folder(tmp_path, units, [needs_validation_record("fp-a")])
    full = read_output_state(path).records

    (path / "findings.json").unlink()
    without_findings = read_output_state(path).records
    (path / "findings.json").write_text("{not json", encoding="utf-8")
    unreadable_findings = read_output_state(path).records
    (path / "findings.json").write_text('{"fingerprint": "fp-a"}', encoding="utf-8")
    not_a_list = read_output_state(path).records

    assert len({full, without_findings}) == 2
    assert without_findings == unreadable_findings == not_a_list
