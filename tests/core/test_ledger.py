import json
from typing import Any

import pytest

from audit_fixtures import (
    ADMIN_REFS,
    ROUTER_REFS,
    UNUSUAL_REFS,
    attempt_of,
    ledger_unit,
    needs_validation_record,
    rejected_record,
    source_check,
)
from muninn.core.ledger import (
    CanonicalRefs,
    HandleTable,
    NewUnit,
    largest_wave,
    new_unit,
    overview,
    reassigned,
    record_problems,
    with_fields,
    with_record,
    with_units,
    without_record,
)

ROUTER_ID = "router-id"
ADMIN_ID = "admin-id"


def spec(**extra: Any) -> NewUnit:
    values: dict[str, Any] = {
        "canonical_refs": ROUTER_REFS,
        "surface": "Update a user",
        "boundary": "Only the owner updates a user",
        "subsystem": "API",
        "attack_class": "Access control",
        "starting_paths": ["src/router.ts"],
    }
    values.update(extra)
    return NewUnit.model_validate(values)


def covered(coverage_id: str, refs: dict[str, str]) -> dict[str, Any]:
    unit = ledger_unit(coverage_id, refs)
    unit.update(
        status="covered",
        agent_id="hunter-1",
        reviewed_paths=["src/router.ts"],
        local_checks=[source_check()],
    )
    return unit


def test_a_new_unit_has_every_field_of_the_ledger_and_empty_evidence() -> None:
    unit = new_unit(spec(), ROUTER_ID, wave=1)

    assert unit == {
        "coverage_id": ROUTER_ID,
        "canonical_refs": ROUTER_REFS,
        "surface": "Update a user",
        "boundary": "Only the owner updates a user",
        "subsystem": "API",
        "attack_class": "Access control",
        "starting_paths": ["src/router.ts"],
        "ordinary_attack_class_block": None,
        "selected_companion_blocks": [],
        "excluded_blocks": [],
        "prior_status": "none",
        "attempts": [],
        "wave": 1,
        "status": "planned",
        "agent_id": None,
        "reviewed_paths": [],
        "local_checks": [],
        "result_fingerprints": [],
        "unresolved": [],
    }
    assert list(unit)[:6] == [
        "coverage_id",
        "canonical_refs",
        "surface",
        "boundary",
        "subsystem",
        "attack_class",
    ]


def test_the_given_fields_of_a_new_unit_are_kept() -> None:
    unit = new_unit(
        spec(
            ordinary_attack_class_block="ATTACK-CLASSES.md#Access control",
            selected_companion_blocks=["ATTACK-CLASSES.md#Core discipline"],
            excluded_blocks=[{"block": "ATTACK-CLASSES.md#Parsing", "reason": "No parser"}],
            prior_status="new",
            status="deferred",
            unresolved=["Out of the time budget"],
        ),
        ROUTER_ID,
        wave=3,
    )

    assert unit["ordinary_attack_class_block"] == "ATTACK-CLASSES.md#Access control"
    assert unit["selected_companion_blocks"] == ["ATTACK-CLASSES.md#Core discipline"]
    assert unit["excluded_blocks"] == [
        {"block": "ATTACK-CLASSES.md#Parsing", "reason": "No parser"}
    ]
    assert unit["prior_status"] == "new"
    assert unit["status"] == "deferred"
    assert unit["unresolved"] == ["Out of the time budget"]
    assert unit["wave"] == 3


def test_a_lifecycle_goes_in_the_unit_and_in_its_canonical_references() -> None:
    refs = {**ROUTER_REFS, "lifecycle": "Account deletion"}

    unit = new_unit(spec(canonical_refs=refs, lifecycle="Deleting an account"), ROUTER_ID, 1)

    assert unit["canonical_refs"] == refs
    assert unit["lifecycle"] == "Deleting an account"


def test_a_unit_without_a_lifecycle_has_none_in_its_references() -> None:
    unit = new_unit(spec(), ROUTER_ID, 1)

    assert "lifecycle" not in unit
    assert "lifecycle" not in unit["canonical_refs"]
    assert CanonicalRefs.model_validate(ROUTER_REFS).lifecycle is None


@pytest.mark.parametrize("status", ["covered", "candidate", "in_progress", "blocked"])
def test_a_new_unit_cannot_start_with_a_result(status: str) -> None:
    with pytest.raises(ValueError, match="status"):
        spec(status=status)


def test_a_unit_that_names_an_unknown_field_is_refused() -> None:
    with pytest.raises(ValueError, match="agent_id"):
        spec(agent_id="hunter-1")


def test_the_wave_of_a_new_unit_is_the_largest_in_the_ledger_or_1() -> None:
    first = ledger_unit(ROUTER_ID, ROUTER_REFS)
    second = {**ledger_unit(ADMIN_ID, ADMIN_REFS), "wave": 3}

    assert largest_wave([]) == 1
    assert largest_wave([first]) == 1
    assert largest_wave([first, second]) == 3


def test_an_integral_float_wave_counts_as_that_integer() -> None:
    unit = {**ledger_unit(ROUTER_ID, ROUTER_REFS), "wave": 2.0}

    wave = largest_wave([unit])

    assert wave == 2
    assert isinstance(wave, int)


def test_added_units_are_sorted_by_coverage_id_with_the_old_ones() -> None:
    old = [ledger_unit("b", ROUTER_REFS)]

    units = with_units(old, [new_unit(spec(), "c", 1), new_unit(spec(), "a", 1)])

    assert [unit["coverage_id"] for unit in units] == ["a", "b", "c"]
    assert [unit["coverage_id"] for unit in old] == ["b"]


def test_a_unit_whose_coverage_id_is_in_the_ledger_is_refused() -> None:
    with pytest.raises(ValueError, match="already"):
        with_units([ledger_unit("a", ROUTER_REFS)], [new_unit(spec(), "a", 1)])


def test_two_new_units_with_the_same_coverage_id_are_refused() -> None:
    with pytest.raises(ValueError, match="twice"):
        with_units([], [new_unit(spec(), "a", 1), new_unit(spec(), "a", 1)])


def test_changed_fields_replace_the_old_ones_and_leave_the_unit_given() -> None:
    unit = ledger_unit(ROUTER_ID, ROUTER_REFS)

    changed = with_fields(
        unit, {"status": "deferred", "unresolved": ["Not in scope"], "hardening": ["a note"]}
    )

    assert changed["status"] == "deferred"
    assert changed["unresolved"] == ["Not in scope"]
    assert changed["hardening"] == ["a note"]
    assert changed["surface"] == unit["surface"]
    assert unit["status"] == "planned"
    assert "hardening" not in unit


@pytest.mark.parametrize("field", ["coverage_id", "canonical_refs"])
def test_the_identity_of_a_unit_cannot_be_changed_with_fields(field: str) -> None:
    with pytest.raises(ValueError, match=field):
        with_fields(ledger_unit(ROUTER_ID, ROUTER_REFS), {field: "x"})


def test_no_fields_to_change_is_refused() -> None:
    with pytest.raises(ValueError, match="no fields"):
        with_fields(ledger_unit(ROUTER_ID, ROUTER_REFS), {})


def test_a_reassigned_unit_archives_its_evidence_with_the_reason_and_is_planned_again() -> None:
    unit = covered(ROUTER_ID, ROUTER_REFS)

    again = reassigned(unit, "The hunter stopped before the handler.")

    assert again["status"] == "planned"
    assert again["agent_id"] is None
    assert again["wave"] == 2
    assert again["reviewed_paths"] == []
    assert again["local_checks"] == []
    assert again["result_fingerprints"] == []
    assert again["unresolved"] == []
    assert again["attempts"] == [
        {
            "wave": 1,
            "status": "covered",
            "agent_id": "hunter-1",
            "reviewed_paths": ["src/router.ts"],
            "local_checks": [source_check()],
            "result_fingerprints": [],
            "unresolved": [],
            "reassignment_reason": "The hunter stopped before the handler.",
        }
    ]
    assert unit["status"] == "covered"
    assert unit["attempts"] == []


def test_a_candidate_keeps_its_fingerprints_in_the_archived_attempt() -> None:
    unit = ledger_unit(ROUTER_ID, ROUTER_REFS, ("fp-a",))

    again = reassigned(unit, "Needs another look.")

    assert again["result_fingerprints"] == []
    assert again["attempts"][0]["result_fingerprints"] == ["fp-a"]
    assert again["attempts"][0]["status"] == "candidate"


def test_a_second_reassignment_adds_a_second_attempt() -> None:
    once = reassigned(covered(ROUTER_ID, ROUTER_REFS), "First reason.")
    once.update(status="covered", agent_id="hunter-2", reviewed_paths=["src/a.ts"])
    once["local_checks"] = [{**source_check("hunter-2"), "reviewed_paths": ["src/a.ts"]}]

    twice = reassigned(once, "Second reason.")

    assert twice["wave"] == 3
    assert [attempt["wave"] for attempt in twice["attempts"]] == [1, 2]
    assert [attempt["reassignment_reason"] for attempt in twice["attempts"]] == [
        "First reason.",
        "Second reason.",
    ]


@pytest.mark.parametrize("status", ["planned", "in_progress", "deferred", "out_of_scope"])
def test_a_unit_with_no_result_cannot_be_reassigned(status: str) -> None:
    unit = {**ledger_unit(ROUTER_ID, ROUTER_REFS), "status": status}

    with pytest.raises(ValueError, match="covered, candidate or blocked"):
        reassigned(unit, "Why.")


def test_a_record_goes_into_the_records_in_fingerprint_order() -> None:
    records = [needs_validation_record("fp-b")]

    after = with_record(records, needs_validation_record("fp-a"))

    assert [record["fingerprint"] for record in after] == ["fp-a", "fp-b"]
    assert [record["fingerprint"] for record in records] == ["fp-b"]


def test_a_record_with_a_known_fingerprint_replaces_the_old_one() -> None:
    records = [needs_validation_record("fp-a"), needs_validation_record("fp-b")]
    newer = {**rejected_record("fp-a"), "title": "A newer title"}

    after = with_record(records, newer)

    assert [record["fingerprint"] for record in after] == ["fp-a", "fp-b"]
    assert after[0]["verdict"] == "rejected"
    assert after[0]["title"] == "A newer title"


def test_a_record_is_removed_by_its_fingerprint() -> None:
    records = [needs_validation_record("fp-a"), needs_validation_record("fp-b")]

    assert [record["fingerprint"] for record in without_record(records, "fp-a")] == ["fp-b"]


def test_removing_a_record_that_is_not_there_is_refused() -> None:
    with pytest.raises(ValueError, match="fp-x"):
        without_record([needs_validation_record("fp-a")], "fp-x")


def test_a_record_that_a_unit_lists_has_no_problem() -> None:
    units = [ledger_unit(ROUTER_ID, ROUTER_REFS, ("fp-a",))]

    assert record_problems(needs_validation_record("fp-a"), units) == []


def test_a_record_that_only_an_archived_attempt_lists_has_no_problem() -> None:
    unit = ledger_unit(ROUTER_ID, ROUTER_REFS)
    unit["attempts"] = [{**attempt_of("hunter-1"), "result_fingerprints": ["fp-a"]}]

    assert record_problems(needs_validation_record("fp-a"), [unit]) == []


def test_a_record_that_no_unit_lists_is_a_problem() -> None:
    [problem] = record_problems(
        needs_validation_record("fp-z"), [ledger_unit(ROUTER_ID, ROUTER_REFS, ("fp-a",))]
    )

    assert "fp-z" in problem
    assert "result_fingerprints" in problem


def test_a_confirmed_record_is_a_problem() -> None:
    units = [ledger_unit(ROUTER_ID, ROUTER_REFS, ("fp-a",))]
    record = {**needs_validation_record("fp-a"), "verdict": "confirmed"}

    [problem] = record_problems(record, units)

    assert "confirmed" in problem


def test_a_record_with_no_fingerprint_is_a_problem() -> None:
    record = needs_validation_record()
    del record["fingerprint"]

    [problem] = record_problems(record, [])

    assert "fingerprint" in problem


def test_handles_follow_the_order_the_units_were_made_in() -> None:
    table = HandleTable().with_units([ledger_unit("b", ROUTER_REFS)])
    table = table.with_units(
        [ledger_unit("a", ROUTER_REFS), ledger_unit("b", ROUTER_REFS), ledger_unit("c", ADMIN_REFS)]
    )

    assert table.handle("b") == "u1"
    assert table.handle("a") == "u2"
    assert table.handle("c") == "u3"


def test_units_that_have_no_handle_get_them_in_coverage_id_order() -> None:
    units = [ledger_unit(name, ROUTER_REFS) for name in ("m", "c", "x")]

    table = HandleTable().with_units(units)

    assert [table.handle(name) for name in ("c", "m", "x")] == ["u1", "u2", "u3"]


def test_a_handle_never_changes_when_units_are_added_or_gone() -> None:
    first = HandleTable().with_units([ledger_unit("m", ROUTER_REFS)])

    later = first.with_units([ledger_unit("a", ROUTER_REFS)])
    gone = later.with_units([ledger_unit("a", ROUTER_REFS)]).with_units(
        [ledger_unit("a", ROUTER_REFS), ledger_unit("z", ROUTER_REFS)]
    )

    assert later.handle("m") == "u1"
    assert later.handle("a") == "u2"
    assert gone.handle("a") == "u2"
    assert gone.handle("z") == "u3"


def test_a_handle_and_a_full_coverage_id_name_the_same_unit() -> None:
    units = [ledger_unit("a", ROUTER_REFS), ledger_unit("b", ADMIN_REFS)]
    table = HandleTable().with_units(units)

    assert table.resolve("u2", units) == "b"
    assert table.resolve("b", units) == "b"


@pytest.mark.parametrize("name", ["u9", "u0", "U1", "nothing", "", "u1 "])
def test_a_name_that_is_no_unit_is_refused_with_a_way_to_list_them(name: str) -> None:
    units = [ledger_unit("a", ROUTER_REFS)]
    table = HandleTable().with_units(units)

    with pytest.raises(ValueError, match="ledger_overview"):
        table.resolve(name, units)


def test_a_handle_of_a_unit_that_left_the_ledger_is_refused() -> None:
    table = HandleTable().with_units([ledger_unit("a", ROUTER_REFS), ledger_unit("b", ADMIN_REFS)])

    with pytest.raises(ValueError, match="u2"):
        table.resolve("u2", [ledger_unit("a", ROUTER_REFS)])


def test_the_table_round_trips_through_its_json() -> None:
    table = HandleTable().with_units([ledger_unit("a", ROUTER_REFS), ledger_unit("b", ADMIN_REFS)])

    again = HandleTable.from_json(json.loads(json.dumps(table.to_json())))

    assert again == table
    assert again.handle("b") == "u2"


@pytest.mark.parametrize("data", [[], {}, {"units": "a"}, {"units": [1]}, {"units": ["a", "a"]}])
def test_a_table_that_is_not_a_list_of_distinct_coverage_ids_is_refused(data: object) -> None:
    with pytest.raises(ValueError, match="handle table"):
        HandleTable.from_json(data)


def one_line_each(text: str) -> list[str]:
    return text.splitlines()


def test_the_overview_has_a_line_for_each_unit_and_each_record() -> None:
    units = [
        covered("a", ROUTER_REFS),
        ledger_unit("b", UNUSUAL_REFS, ("fp-a", "fp-b")),
        ledger_unit("c", ADMIN_REFS),
    ]
    units[0]["surface"] = "Update a user"
    units[1]["unresolved"] = ["one", "two"]
    table = HandleTable().with_units(units)
    records = [needs_validation_record("fp-a"), rejected_record("fp-b")]

    lines = one_line_each(overview(units, records, table))

    unit_lines = [line for line in lines if line.startswith("u")]
    record_lines = [line for line in lines if line.startswith("fp-")]
    assert len(unit_lines) == 3
    assert unit_lines[0].startswith("u1 covered hunter-1 wave 1")
    assert "fp-a" in unit_lines[1]
    assert "fp-b" in unit_lines[1]
    assert "2 unresolved" in unit_lines[1]
    assert unit_lines[2].startswith("u3 planned - wave 1")
    assert "Update a user" in unit_lines[0]
    assert len(record_lines) == 2
    assert record_lines[0].startswith("fp-a needs_validation")
    assert "Unchecked parsed size" in record_lines[0]
    assert record_lines[1].startswith("fp-b rejected")


def test_the_overview_counts_the_checks_of_each_unit() -> None:
    unit = covered("a", ROUTER_REFS)
    unit["local_checks"] = [source_check(), source_check()]

    text = overview([unit], [], HandleTable().with_units([unit]))

    assert "2 checks" in text


def test_an_overview_of_nothing_says_so() -> None:
    assert "no coverage units" in overview([], [], HandleTable())


def test_long_names_are_cut_in_the_overview() -> None:
    unit = ledger_unit("a", ROUTER_REFS)
    unit["surface"] = "S" * 500
    unit["boundary"] = "B" * 500

    [_header, line, *_] = one_line_each(overview([unit], [], HandleTable().with_units([unit])))

    assert len(line) < 250
    assert "S" * 100 not in line


def test_the_overview_of_a_hundred_units_stays_small() -> None:
    units = [
        ledger_unit(f"unit-{number:03d}", ROUTER_REFS, (f"fp-{number}-a", f"fp-{number}-b"))
        for number in range(100)
    ]
    for unit in units:
        unit["surface"] = "A fairly long surface label that names a route " * 3
        unit["boundary"] = "A fairly long boundary label about an ownership check " * 3
    records = [needs_validation_record(f"fp-{number}-a") for number in range(100)]

    text = overview(units, records, HandleTable().with_units(units))

    assert len(text) < 30_000
    assert len(text) * 4 < len(json.dumps(units, indent=2))
