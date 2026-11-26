import copy
from typing import Any

import pytest

from audit_fixtures import (
    ADMIN_REFS,
    ROUTER_REFS,
    candidate_verdict,
    hunter_candidate,
    hunter_entry,
    hunter_reply,
    ledger_unit,
    needs_validation_record,
    rejected_record,
)
from muninn.core.ledger import Candidate, HandleTable, overview
from muninn.core.replies import (
    ReplyKind,
    assignment_problems,
    hunter_refusal,
    planned_again,
    read_hunter,
    read_verdict,
    remembered,
    reply_kind,
    verdict_record,
    with_result,
    with_source_check,
)

ROUTER = "router-id"
ADMIN = "admin-id"
FINGERPRINT = "src-parser-size-hypothesis"


def planned(coverage_id: str = ROUTER, refs: dict[str, str] = ROUTER_REFS) -> dict[str, Any]:
    return ledger_unit(coverage_id, refs)


def in_progress(agent_id: str, coverage_id: str = ROUTER) -> dict[str, Any]:
    return {**planned(coverage_id), "status": "in_progress", "agent_id": agent_id}


def test_the_shape_of_a_reply_tells_who_gave_it() -> None:
    assert reply_kind(hunter_reply([hunter_entry(ROUTER)])) is ReplyKind.HUNTER
    needs = candidate_verdict("needs_validation", needs_validation_record())
    assert reply_kind(needs) is ReplyKind.CANDIDATE_VERIFIER
    assert reply_kind(candidate_verdict("rejected", rejected_record())) is (
        ReplyKind.CANDIDATE_VERIFIER
    )
    assert reply_kind({"decision": "verified", "fingerprint": FINGERPRINT}) is (
        ReplyKind.RECORD_VERIFIER
    )
    replace = {"decision": "replace", "reason": "wrong trace", "record": needs_validation_record()}
    assert reply_kind(replace) is ReplyKind.RECORD_VERIFIER


@pytest.mark.parametrize(
    "value",
    [
        [],
        "text",
        {},
        {"decision": "maybe", "record": needs_validation_record()},
        {"decision": "needs_validation"},
        {"missing_units": []},
    ],
)
def test_a_reply_of_no_known_shape_is_of_no_kind(value: object) -> None:
    assert reply_kind(value) is None


def test_a_hunters_reply_is_read_into_its_entries_and_lists() -> None:
    reply = hunter_reply(
        [hunter_entry(ROUTER, "candidate", (FINGERPRINT,)), hunter_entry(ADMIN)],
        [hunter_candidate(FINGERPRINT)],
        ["a note"],
        [{"surface": "s", "reason": "r"}],
    )

    read = read_hunter(reply)

    assert read.ids == (ROUTER, ADMIN)
    assert [candidate["fingerprint"] for candidate in read.candidates] == [FINGERPRINT]
    assert read.hardening == ("a note",)
    assert read.uncovered == ({"surface": "s", "reason": "r"},)


@pytest.mark.parametrize(
    "value",
    [
        {"units": "x"},
        {"units": ["x"]},
        {"units": [{"disposition": "covered"}]},
        {"units": [{"coverage_id": 3}]},
        {"units": [], "candidates": "x"},
        {"units": [], "hardening": {}},
        {"units": [], "uncovered": "x"},
    ],
)
def test_a_reply_that_does_not_read_as_a_hunters_is_refused(value: object) -> None:
    with pytest.raises(ValueError, match="hunter"):
        read_hunter(value)


def test_a_hunters_reply_without_the_optional_lists_reads() -> None:
    read = read_hunter({"units": [hunter_entry(ROUTER)]})

    assert (read.candidates, read.hardening, read.uncovered) == ((), (), ())


def test_a_reply_is_refused_whole_for_a_unit_named_twice() -> None:
    read = read_hunter(hunter_reply([hunter_entry(ROUTER), hunter_entry(ROUTER)]))

    refusal = hunter_refusal(read, [planned()], "hunter-1")

    assert refusal is not None
    assert "twice" in refusal
    assert ROUTER in refusal


def test_a_reply_is_refused_whole_for_a_unit_that_is_not_in_the_ledger() -> None:
    read = read_hunter(hunter_reply([hunter_entry(ROUTER), hunter_entry("no-such-unit")]))

    refusal = hunter_refusal(read, [planned()], "hunter-1")

    assert refusal is not None
    assert "no-such-unit" in refusal
    assert "not in the ledger" in refusal


def test_a_reply_is_refused_whole_for_a_unit_that_another_sub_agent_owns() -> None:
    read = read_hunter(hunter_reply([hunter_entry(ROUTER)]))

    refusal = hunter_refusal(read, [in_progress("hunter-2")], "hunter-1")

    assert refusal is not None
    assert "hunter-2" in refusal


@pytest.mark.parametrize("units", [[planned()], [in_progress("hunter-1")]])
def test_a_planned_unit_and_the_hunters_own_unit_are_not_refused(units: list[Any]) -> None:
    read = read_hunter(hunter_reply([hunter_entry(ROUTER)]))

    assert hunter_refusal(read, units, "hunter-1") is None


def test_the_units_a_hunter_was_given_must_each_appear_once_and_no_other() -> None:
    read = read_hunter(hunter_reply([hunter_entry(ROUTER), hunter_entry("extra")]))

    problems = assignment_problems(read, [ROUTER, ADMIN])

    assert any(ADMIN in problem and "missing" in problem for problem in problems)
    assert any("extra" in problem and "not assigned" in problem for problem in problems)
    exact = read_hunter(hunter_reply([hunter_entry(ADMIN), hunter_entry(ROUTER)]))
    assert assignment_problems(exact, [ROUTER, ADMIN]) == []
    twice = read_hunter(hunter_reply([hunter_entry(ROUTER), hunter_entry(ROUTER)]))
    assert any("twice" in problem for problem in assignment_problems(twice, [ROUTER]))


def test_a_unit_takes_the_disposition_paths_checks_fingerprints_and_unresolved_facts() -> None:
    entry = hunter_entry(ROUTER, "candidate", (FINGERPRINT,), ("A fact is open.",))

    unit = with_result(in_progress("hunter-1"), entry, "hunter-1")

    assert unit["status"] == "candidate"
    assert unit["agent_id"] == "hunter-1"
    assert unit["reviewed_paths"] == entry["reviewed_paths"]
    assert unit["local_checks"] == entry["checks"]
    assert unit["result_fingerprints"] == [FINGERPRINT]
    assert unit["unresolved"] == ["A fact is open."]
    assert unit["surface"] == ROUTER_REFS["surface"]


def test_a_unit_result_does_not_share_lists_with_the_reply() -> None:
    entry = hunter_entry(ROUTER)
    before = copy.deepcopy(entry)

    unit = with_result(planned(), entry, "hunter-1")
    unit["reviewed_paths"].append("src/other.ts")
    unit["local_checks"][0]["result"] = "changed"

    assert entry == before


def test_a_field_the_hunter_left_out_stays_empty_and_is_not_made_up() -> None:
    unit = with_result(planned(), {"coverage_id": ROUTER, "disposition": "covered"}, "hunter-1")

    assert unit["reviewed_paths"] == []
    assert unit["local_checks"] == []
    assert unit["result_fingerprints"] == []
    assert unit["unresolved"] == []


@pytest.mark.parametrize("disposition", ["planned", "in_progress", "deferred", "done", None, 3])
def test_a_disposition_other_than_covered_candidate_or_blocked_is_refused(
    disposition: object,
) -> None:
    entry = {**hunter_entry(ROUTER), "disposition": disposition}

    with pytest.raises(ValueError, match="disposition"):
        with_result(planned(), entry, "hunter-1")


def test_a_unit_that_goes_back_is_planned_with_no_owner_and_no_evidence() -> None:
    covered = with_result(planned(), hunter_entry(ROUTER, "candidate", (FINGERPRINT,)), "hunter-1")
    covered["attempts"] = [{"wave": 1}]

    unit = planned_again(covered)

    assert unit["status"] == "planned"
    assert unit["agent_id"] is None
    for name in ("reviewed_paths", "local_checks", "result_fingerprints", "unresolved"):
        assert unit[name] == []
    assert unit["attempts"] == [{"wave": 1}]
    assert covered["status"] == "candidate"


def test_a_candidate_is_remembered_only_when_an_applied_unit_lists_its_fingerprint() -> None:
    read = read_hunter(
        hunter_reply(
            [hunter_entry(ROUTER, "candidate", (FINGERPRINT,)), hunter_entry(ADMIN)],
            [hunter_candidate(FINGERPRINT), hunter_candidate("unlisted-one")],
        )
    )
    units = [
        with_result(planned(), read.entries[0], "hunter-1"),
        with_result(planned(ADMIN, ADMIN_REFS), read.entries[1], "hunter-1"),
    ]

    found = remembered(read, units, "hunter-1")

    assert found == {
        FINGERPRINT: Candidate(
            title="Unchecked parsed size", proposed_verdict="needs_validation", agent_id="hunter-1"
        )
    }


def test_a_verifier_reply_gives_the_record_the_verdict_of_its_decision() -> None:
    record = {**needs_validation_record(FINGERPRINT), "verdict": "rejected"}

    verdict = read_verdict(candidate_verdict("needs_validation", record))

    assert verdict.decision == "needs_validation"
    assert verdict_record(verdict)["verdict"] == "needs_validation"
    assert record["verdict"] == "rejected"


@pytest.mark.parametrize(
    "value",
    [
        {"decision": "needs_validation"},
        {"decision": "needs_validation", "record": []},
        {"decision": "needs_validation", "record": {"title": "no fingerprint"}},
        {"decision": "replace", "reason": "x"},
    ],
)
def test_a_verifier_reply_without_a_record_with_a_fingerprint_is_refused(value: object) -> None:
    with pytest.raises(ValueError, match="record"):
        read_verdict(value)


def test_a_record_verifier_that_confirms_has_no_record_to_write() -> None:
    verdict = read_verdict({"decision": "verified", "fingerprint": FINGERPRINT})

    assert (verdict.decision, verdict.record, verdict.fingerprint) == (
        "verified",
        None,
        FINGERPRINT,
    )


def candidate_unit() -> dict[str, Any]:
    return with_result(
        in_progress("hunter-1"), hunter_entry(ROUTER, "candidate", (FINGERPRINT,)), "hunter-1"
    )


def test_a_verifier_check_names_the_files_of_the_trace_and_the_evidence() -> None:
    record = needs_validation_record(FINGERPRINT)
    record["trace"][0]["file"] = "src/handler.c"
    record["evidence"][0]["file"] = "src/store.c"
    record["evidence"].append({"file": "src/handler.c", "line": 4, "description": "x"})

    unit = with_source_check(candidate_unit(), "verifier-1", record)

    check = unit["local_checks"][-1]
    assert check == {
        "agent_id": "verifier-1",
        "reviewed_paths": ["src/handler.c", "src/store.c"],
        "invariant": record["title"],
        "method": "source",
        "result": f"needs_validation: {record['description']}",
        "artifact": None,
    }
    assert unit["agent_id"] == "hunter-1"


def test_the_paths_of_a_unit_stay_the_union_of_the_paths_of_its_checks() -> None:
    record = needs_validation_record(FINGERPRINT)

    unit = with_source_check(candidate_unit(), "verifier-1", record)

    union = {path for check in unit["local_checks"] for path in check["reviewed_paths"]}
    assert set(unit["reviewed_paths"]) == union == {"src/router.ts", "src/handler.c"}
    assert len(unit["reviewed_paths"]) == len(union)


def test_a_check_of_the_same_verifier_is_replaced_not_added() -> None:
    record = needs_validation_record(FINGERPRINT)
    once = with_source_check(candidate_unit(), "verifier-1", record)
    record["trace"][0]["file"] = "src/other.c"

    twice = with_source_check(once, "verifier-1", {**record, "verdict": "rejected"})

    owners = [check["agent_id"] for check in twice["local_checks"]]
    assert owners == ["hunter-1", "verifier-1"]
    assert twice["local_checks"][-1]["result"].startswith("rejected: ")
    assert "src/other.c" in twice["reviewed_paths"]
    assert "src/handler.c" in twice["reviewed_paths"]


def test_the_result_of_a_check_is_cut_to_the_limit_of_the_validator() -> None:
    record = {**needs_validation_record(FINGERPRINT), "description": "word " * 2000}

    unit = with_source_check(candidate_unit(), "verifier-1", record)

    result = unit["local_checks"][-1]["result"]
    assert len(result) <= 4096
    assert result == result.strip()
    assert result.startswith("needs_validation: word word")


def test_a_check_of_a_record_without_a_title_or_a_description_is_refused() -> None:
    record = needs_validation_record(FINGERPRINT)
    del record["title"]

    with pytest.raises(ValueError, match="title"):
        with_source_check(candidate_unit(), "verifier-1", record)


def test_the_overview_lists_the_candidates_of_the_hunters_and_whether_a_record_exists() -> None:
    units = [candidate_unit()]
    candidates = {
        FINGERPRINT: Candidate("Unchecked parsed size", "needs_validation", "hunter-1"),
        "other-one": Candidate("Another claim", "rejected", "hunter-2"),
    }
    records = [needs_validation_record(FINGERPRINT)]

    lines = overview(units, records, HandleTable().with_units(units), candidates).splitlines()

    [first] = [line for line in lines if line.startswith(FINGERPRINT) and "hunter-1" in line]
    [second] = [line for line in lines if line.startswith("other-one")]
    assert "needs_validation" in first
    assert "Unchecked parsed size" in first
    assert "no record" not in first
    assert "hunter-2" in second
    assert "rejected" in second
    assert "no record" in second


def test_the_overview_without_candidates_is_what_it_was() -> None:
    units = [candidate_unit()]
    table = HandleTable().with_units(units)

    assert overview(units, [], table, {}) == overview(units, [], table)
    assert "candidates" not in overview(units, [], table)


@pytest.mark.parametrize("fingerprint", [None, "", 7, ["a"]])
def test_a_verified_decision_without_a_fingerprint_is_refused(fingerprint: Any) -> None:
    value = {"decision": "verified"}
    if fingerprint is not None:
        value["fingerprint"] = fingerprint

    with pytest.raises(ValueError, match="fingerprint"):
        read_verdict(value)


def test_a_check_is_cut_to_the_limit_of_the_validator_in_utf_16_units() -> None:
    record = {**needs_validation_record(), "description": "\U0001f600" * 2040}

    check = with_source_check(planned(), "verifier-1", record)["local_checks"][-1]

    assert len(check["result"].encode("utf-16-le")) // 2 <= 4096
    assert len(check["result"]) > 2000


def test_a_hunter_check_with_method_local_cannot_be_copied_into_a_unit() -> None:
    entry = hunter_entry(ROUTER)
    entry["checks"][0] = {**entry["checks"][0], "method": "local", "artifact": "a/b"}

    with pytest.raises(ValueError, match="local"):
        with_result(planned(), entry, "hunter-1")
