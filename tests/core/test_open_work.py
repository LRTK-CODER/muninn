from typing import Any

import pytest

from muninn.core.audit import OpenFingerprint, OpenUnit, open_work


def unit(
    coverage_id: object, status: object = "covered", *fingerprints: object, agent: object = None
) -> dict[str, Any]:
    return {
        "coverage_id": coverage_id,
        "status": status,
        "agent_id": agent,
        "result_fingerprints": list(fingerprints),
    }


def record(fingerprint: object) -> dict[str, Any]:
    return {"verdict": "needs_validation", "fingerprint": fingerprint}


def test_a_ledger_with_every_unit_finished_and_every_fingerprint_recorded_has_no_open_work() -> (
    None
):
    units = [unit("u1", "candidate", "a"), unit("u2", "covered"), unit("u3", "deferred")]

    work = open_work(units, [record("a")], architecture=True)

    assert not work
    assert work.keys == frozenset()
    assert (work.missing, work.units, work.fingerprints) == ((), (), ())


def test_a_missing_architecture_file_is_open_work() -> None:
    work = open_work([unit("u1")], [], architecture=False)

    assert work
    assert work.missing == ("architecture.md",)


@pytest.mark.parametrize("units", [[], None, {}, "units", 3, {"coverage_id": "u1"}])
def test_a_ledger_that_is_absent_or_holds_no_unit_is_open_work(units: object) -> None:
    work = open_work(units, [], architecture=True)

    assert work
    assert work.missing == ("coverage units",)
    assert (work.units, work.fingerprints) == ((), ())


def test_both_missing_things_are_named_in_a_stable_order() -> None:
    assert open_work(None, None, architecture=False).missing == (
        "architecture.md",
        "coverage units",
    )


def test_a_planned_and_an_in_progress_unit_are_open_and_the_others_are_not() -> None:
    units = [
        unit("u1", "planned"),
        unit("u2", "in_progress", agent="hunter-2"),
        unit("u3", "covered"),
        unit("u4", "blocked"),
        unit("u5", "deferred"),
        unit("u6", "out_of_scope"),
        unit("u7", "not_applicable"),
        unit("u8", "candidate"),
    ]

    work = open_work(units, [], architecture=True)

    assert work.units == (
        OpenUnit(name="u1", status="planned", agent_id=None),
        OpenUnit(name="u2", status="in_progress", agent_id="hunter-2"),
    )
    assert work.missing == ()


def test_a_unit_without_a_coverage_id_is_named_by_its_position() -> None:
    units = [unit("u1", "covered"), {"status": "planned"}, unit(7, "in_progress")]

    work = open_work(units, [], architecture=True)

    assert [open_unit.name for open_unit in work.units] == ["at position 1", "at position 2"]


def test_a_fingerprint_that_a_unit_lists_and_no_record_holds_is_open_with_its_unit() -> None:
    units = [unit("u1", "candidate", "a", "b"), unit("u2", "candidate", "c")]

    work = open_work(units, [record("a"), record("c")], architecture=True)

    assert work.fingerprints == (OpenFingerprint(fingerprint="b", unit="u1"),)


def test_an_absent_findings_file_counts_as_no_records() -> None:
    units = [unit("u1", "candidate", "a"), unit("u2", "candidate", "b")]

    absent: list[object] = [None, [], "not a list", {"fingerprint": "a"}]
    for records in absent:
        work = open_work(units, records, architecture=True)

        assert [found.fingerprint for found in work.fingerprints] == ["a", "b"]


def test_a_fingerprint_that_two_units_list_is_open_once_with_the_first_unit() -> None:
    units = [unit("u1", "candidate", "a"), unit("u2", "candidate", "a")]

    work = open_work(units, [], architecture=True)

    assert work.fingerprints == (OpenFingerprint(fingerprint="a", unit="u1"),)


def test_a_fingerprint_of_an_archived_attempt_is_not_open() -> None:
    reassigned = unit("u1", "covered")
    reassigned["attempts"] = [{"agent_id": "old-1", "result_fingerprints": ["archived"]}]

    assert not open_work([reassigned], [], architecture=True)


def test_malformed_entries_are_skipped() -> None:
    units: list[object] = [
        "text",
        None,
        3,
        ["planned"],
        {"coverage_id": "u1", "status": ["planned"]},
        {"coverage_id": "u2", "status": "candidate", "result_fingerprints": "a"},
        {"coverage_id": "u3", "status": "candidate", "result_fingerprints": [1, None, "b"]},
        {"coverage_id": "u4", "status": "planned", "agent_id": 5},
    ]
    records: list[object] = ["text", None, {"fingerprint": 3}, {"verdict": "rejected"}]

    work = open_work(units, records, architecture=True)

    assert work.units == (OpenUnit(name="u4", status="planned", agent_id=None),)
    assert work.fingerprints == (OpenFingerprint(fingerprint="b", unit="u3"),)
    assert work.missing == ()


def test_the_key_of_a_unit_holds_its_status_so_a_changed_status_is_a_closed_and_an_open_item() -> (
    None
):
    planned = open_work([unit("u1", "planned")], [], architecture=True)
    started = open_work([unit("u1", "in_progress", agent="hunter-1")], [], architecture=True)

    assert planned.keys != started.keys
    assert planned.keys & started.keys == frozenset()
    assert planned.keys == open_work([unit("u1", "planned")], [], architecture=True).keys


def test_the_key_of_a_unit_with_no_id_holds_its_position() -> None:
    first = open_work([{"status": "planned"}], [], architecture=True)
    second = open_work([unit("u1", "covered"), {"status": "planned"}], [], architecture=True)

    assert first.keys != second.keys


def test_every_kind_of_item_has_a_key_of_its_own() -> None:
    work = open_work([unit("a", "planned"), unit("u2", "candidate", "a")], [], architecture=False)

    assert len(work.keys) == 3
    assert len(open_work(None, None, architecture=False).keys) == 2


def test_a_closed_item_leaves_the_keys_and_an_open_one_stays() -> None:
    before = open_work([unit("u1", "planned"), unit("u2", "planned")], [], architecture=True)
    after = open_work([unit("u1", "covered"), unit("u2", "planned")], [], architecture=True)

    assert len(before.keys) == 2
    assert after.keys < before.keys
    assert len(before.keys - after.keys) == 1


def test_a_missing_report_is_open_work_named_after_the_other_missing_things() -> None:
    work = open_work([unit("u1")], [], architecture=True, report=False)

    assert work
    assert work.missing == ("REPORT.md",)
    assert not work.stale_report
    assert open_work(None, None, architecture=False, report=False).missing == (
        "architecture.md",
        "coverage units",
        "REPORT.md",
    )


def test_a_report_that_is_there_is_not_missing_by_default() -> None:
    assert not open_work([unit("u1")], [], architecture=True)
    assert not open_work([unit("u1")], [], architecture=True, report=True)


def test_a_stale_report_is_open_work() -> None:
    work = open_work([unit("u1")], [], architecture=True, report=True, stale_report=True)

    assert work
    assert work.stale_report
    assert work.missing == ()
    assert (work.units, work.fingerprints) == ((), ())


def test_a_report_that_is_not_there_is_never_stale() -> None:
    work = open_work([unit("u1")], [], architecture=True, report=False, stale_report=True)

    assert work.missing == ("REPORT.md",)
    assert not work.stale_report


def test_the_keys_hold_the_missing_report_and_the_stale_report() -> None:
    missing = open_work([unit("u1")], [], architecture=True, report=False)
    stale = open_work([unit("u1")], [], architecture=True, report=True, stale_report=True)

    assert missing.keys == frozenset({("missing", "REPORT.md")})
    assert stale.keys == frozenset({("stale", "REPORT.md")})
    assert missing.keys & stale.keys == frozenset()


def test_every_kind_of_item_has_a_key_of_its_own_with_the_report_kinds() -> None:
    work = open_work(
        [unit("a", "planned"), unit("u2", "candidate", "a")],
        [],
        architecture=False,
        report=True,
        stale_report=True,
    )

    assert len(work.keys) == 4
    assert open_work(None, None, architecture=False, report=False).keys == frozenset(
        {("missing", "architecture.md"), ("missing", "coverage units"), ("missing", "REPORT.md")}
    )


def test_a_report_that_was_written_again_leaves_the_keys() -> None:
    before = open_work([unit("u1")], [], architecture=True, report=True, stale_report=True)
    after = open_work([unit("u1")], [], architecture=True, report=True, stale_report=False)

    assert before.keys - after.keys == frozenset({("stale", "REPORT.md")})
    assert not after
