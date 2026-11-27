from dataclasses import replace

from devgates.merge_model import ChangedFile, MergeFacts, RoundFact
from devgates.merge_rules import RULES, decide
from gates.test_merge_decide import facts, flow_change, review


def round_fact(**changes: object) -> RoundFact:
    base = RoundFact(
        name="probe-314",
        frozen_at="2026-11-27T06:00:00Z",
        verdict="pass",
        commit="c" * 40,
        commit_patch_id="p1",
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def with_round(**changes: object) -> MergeFacts:
    return replace(facts(), round=round_fact(**changes))


def refused_by(subject: MergeFacts, rule: str) -> list[str]:
    return [refusal.reason for refusal in decide(subject) if refusal.rule == rule]


def test_the_two_rules_are_entries_of_the_table_and_run_no_code() -> None:
    by_name = {rule.name: rule for rule in RULES}

    assert {"round_verdict", "flow_needs_round"} <= set(by_name)
    assert not by_name["round_verdict"].runs_code
    assert not by_name["flow_needs_round"].runs_code


def test_a_branch_that_no_round_names_is_not_asked_for_a_verdict() -> None:
    assert refused_by(facts(), "round_verdict") == []


def test_a_round_that_passed_on_the_same_code_is_let_through() -> None:
    assert decide(with_round()) == []


def test_a_round_whose_verdict_is_none_refuses_and_names_the_round_and_the_verdict() -> None:
    [reason] = refused_by(with_round(verdict="none"), "round_verdict")

    assert "probe-314" in reason
    assert "none" in reason


def test_a_round_whose_verdict_is_fail_refuses() -> None:
    [reason] = refused_by(with_round(verdict="fail"), "round_verdict")

    assert "probe-314" in reason
    assert "fail" in reason


def test_a_round_with_no_stored_verdict_refuses_and_says_to_read_it() -> None:
    [refusal] = [r for r in decide(with_round(verdict=None)) if r.rule == "round_verdict"]

    assert "probe-314" in refusal.reason
    assert "no verdict" in refusal.reason
    assert "devgates.round read probe-314" in refusal.do


def test_a_pass_whose_measured_code_differs_from_the_head_refuses_and_says_the_code_changed() -> (
    None
):
    [reason] = refused_by(with_round(commit_patch_id="other"), "round_verdict")

    assert "probe-314" in reason
    assert "changed after" in reason


def test_a_pass_whose_measured_commit_cannot_be_found_refuses() -> None:
    [reason] = refused_by(with_round(commit_patch_id=None), "round_verdict")

    assert "probe-314" in reason
    assert "measured commit" in reason


def test_a_pass_with_no_measured_commit_refuses() -> None:
    assert refused_by(with_round(commit=None, commit_patch_id=None), "round_verdict")


def test_a_change_to_an_existing_flow_with_no_round_for_the_branch_is_refused() -> None:
    subject = replace(facts(files=flow_change(), reviews=(review(1),)), existing_flows=("audit",))

    [refusal] = [r for r in decide(subject) if r.rule == "flow_needs_round"]

    assert "audit" in refusal.reason
    assert "merge_gate" in refusal.do


def test_a_change_to_an_existing_flow_with_a_round_for_the_branch_is_not_asked_again() -> None:
    subject = replace(
        facts(files=flow_change(), reviews=(review(1),), round=round_fact()),
        existing_flows=("audit",),
    )

    assert refused_by(subject, "flow_needs_round") == []


def test_a_flow_folder_the_pull_request_adds_is_not_asked_for_a_round() -> None:
    subject = facts(
        files=(ChangedFile("src/muninn/flows/new/flow.yaml", 10, 0),), reviews=(review(1),)
    )

    assert subject.existing_flows == ()
    assert refused_by(subject, "flow_needs_round") == []
