import copy
from typing import Any

import pytest

from muninn.core.audit import record_digest


def unit(
    coverage_id: object = "u1", status: object = "candidate", *fingerprints: object
) -> dict[str, Any]:
    return {
        "coverage_id": coverage_id,
        "status": status,
        "agent_id": "hunter-1",
        "result_fingerprints": list(fingerprints),
        "unresolved": [],
        "local_checks": [],
    }


def record(fingerprint: object = "fp-a", title: object = "Missing check") -> dict[str, Any]:
    return {"verdict": "needs_validation", "fingerprint": fingerprint, "title": title}


UNITS = [unit("u1", "candidate", "fp-a", "fp-b"), unit("u2", "covered")]
RECORDS = [record("fp-a"), record("fp-b")]


def test_the_digest_is_a_sha256_hex_string() -> None:
    digest = record_digest(UNITS, RECORDS)

    assert len(digest) == 64
    assert int(digest, 16) >= 0
    assert digest == digest.lower()


def test_the_same_content_gives_the_same_digest() -> None:
    assert record_digest(UNITS, RECORDS) == record_digest(
        copy.deepcopy(UNITS), copy.deepcopy(RECORDS)
    )


def test_records_in_another_order_give_the_same_digest() -> None:
    assert record_digest(UNITS, RECORDS) == record_digest(UNITS, list(reversed(RECORDS)))


def test_units_in_another_order_give_the_same_digest() -> None:
    assert record_digest(UNITS, RECORDS) == record_digest(list(reversed(UNITS)), RECORDS)


def test_the_fingerprints_of_a_unit_in_another_order_give_the_same_digest() -> None:
    swapped = [unit("u1", "candidate", "fp-b", "fp-a"), UNITS[1]]

    assert record_digest(UNITS, RECORDS) == record_digest(swapped, RECORDS)


def test_the_order_of_the_keys_of_a_record_does_not_matter() -> None:
    reordered = [dict(reversed(list(item.items()))) for item in RECORDS]

    assert record_digest(UNITS, RECORDS) == record_digest(UNITS, reordered)


@pytest.mark.parametrize("field", ["unresolved", "local_checks", "agent_id", "reviewed_paths"])
def test_a_field_of_a_unit_other_than_id_status_and_fingerprints_is_not_in_the_digest(
    field: str,
) -> None:
    changed = copy.deepcopy(UNITS)
    changed[0][field] = ["something else"]

    assert record_digest(UNITS, RECORDS) == record_digest(changed, RECORDS)


def test_a_new_record_changes_the_digest() -> None:
    assert record_digest(UNITS, RECORDS) != record_digest(UNITS, [*RECORDS, record("fp-c")])


def test_a_changed_field_of_a_record_changes_the_digest() -> None:
    changed = [record("fp-a", "Another title"), RECORDS[1]]

    assert record_digest(UNITS, RECORDS) != record_digest(UNITS, changed)


def test_a_changed_field_deep_in_a_record_changes_the_digest() -> None:
    nested = [{**record("fp-a"), "trace": [{"file": "a.py", "line": 1}]}, RECORDS[1]]
    moved = [{**record("fp-a"), "trace": [{"file": "a.py", "line": 2}]}, RECORDS[1]]

    assert record_digest(UNITS, nested) != record_digest(UNITS, moved)


def test_a_changed_unit_status_changes_the_digest() -> None:
    changed = [unit("u1", "candidate", "fp-a", "fp-b"), unit("u2", "deferred")]

    assert record_digest(UNITS, RECORDS) != record_digest(changed, RECORDS)


def test_a_changed_fingerprint_list_changes_the_digest() -> None:
    fewer = [unit("u1", "candidate", "fp-a"), UNITS[1]]
    other = [unit("u1", "candidate", "fp-a", "fp-z"), UNITS[1]]

    assert record_digest(UNITS, RECORDS) != record_digest(fewer, RECORDS)
    assert record_digest(UNITS, RECORDS) != record_digest(other, RECORDS)


def test_a_changed_coverage_id_or_an_added_unit_changes_the_digest() -> None:
    renamed = [unit("u9", "candidate", "fp-a", "fp-b"), UNITS[1]]

    assert record_digest(UNITS, RECORDS) != record_digest(renamed, RECORDS)
    assert record_digest(UNITS, RECORDS) != record_digest([*UNITS, unit("u3")], RECORDS)


@pytest.mark.parametrize("absent", [None, "not a list", {"fingerprint": "fp-a"}, 3])
def test_records_that_are_not_a_list_give_one_marker_whatever_they_are(absent: object) -> None:
    marker = record_digest(UNITS, None)

    assert record_digest(UNITS, absent) == marker
    assert marker != record_digest(UNITS, [])
    assert marker != record_digest(UNITS, RECORDS)


@pytest.mark.parametrize("absent", [None, "not a list", {"coverage_id": "u1"}, 3])
def test_units_that_are_not_a_list_give_one_marker_whatever_they_are(absent: object) -> None:
    marker = record_digest(None, RECORDS)

    assert record_digest(absent, RECORDS) == marker
    assert marker != record_digest([], RECORDS)
    assert marker != record_digest(UNITS, RECORDS)


def test_the_marker_of_one_file_does_not_hide_a_change_in_the_other() -> None:
    assert record_digest(None, RECORDS) != record_digest(None, [*RECORDS, record("fp-c")])
    assert record_digest(UNITS, None) != record_digest([UNITS[0]], None)


def test_an_entry_that_is_not_an_object_is_skipped_in_the_units() -> None:
    assert record_digest([*UNITS, "text", None, 3, ["planned"]], RECORDS) == record_digest(
        UNITS, RECORDS
    )


def test_an_entry_that_is_not_an_object_still_counts_as_a_record() -> None:
    assert record_digest(UNITS, [*RECORDS, "text"]) != record_digest(UNITS, RECORDS)


def test_a_unit_with_odd_values_is_digested_without_an_error() -> None:
    odd: list[object] = [
        {"coverage_id": 7, "status": ["planned"], "result_fingerprints": "a"},
        {"coverage_id": None, "status": None, "result_fingerprints": [1, None, "b", [2]]},
        {"result_fingerprints": [{"x": 1}, "z"]},
        {},
    ]

    first = record_digest(odd, RECORDS)

    assert first == record_digest(list(reversed(odd)), RECORDS)
    assert first != record_digest(UNITS, RECORDS)


def test_two_units_that_differ_only_in_their_id_are_both_counted() -> None:
    one = [unit("u1", "covered")]
    two = [unit("u1", "covered"), unit("u1", "covered")]

    assert record_digest(one, RECORDS) != record_digest(two, RECORDS)
