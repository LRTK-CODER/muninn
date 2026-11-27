import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from devgates.round_model import (
    Manifest,
    SlotState,
    make_slots,
    manifest_from_json,
    manifest_to_json,
)
from devgates.round_verdict import Evidence, ReaderOutput, decide, parse_reader_output
from devgates.rule import Line, Operator, RoundRule, parse_rule
from gates.test_rule_parse import EXAMPLE

FROZEN = datetime(2026, 11, 27, 6, 0, 0, tzinfo=UTC)
LATER = FROZEN + timedelta(minutes=5)


def rule(**changes: Any) -> RoundRule:
    parsed = parse_rule(EXAMPLE)
    assert isinstance(parsed, RoundRule)
    return replace(parsed, **changes)


def reader(
    delta: float = 0.08,
    per_app: dict[str, dict[str, float]] | None = None,
    runs: tuple[str, ...] = ("20261127-060500-aaaa",),
    extra: dict[str, float] | None = None,
) -> ReaderOutput:
    apps = (
        per_app
        if per_app is not None
        else {"vampi": {"f3_delta": 0.0}, "crm-saas": {"f3_delta": 0.1}}
    )
    return ReaderOutput({"paired_f3_delta": delta, **(extra or {})}, apps, runs)


def evidence(**changes: Any) -> Evidence:
    base = Evidence(
        integrity=(),
        unfinished=(),
        lost=(),
        reader=reader(),
        round_runs=frozenset({"20261127-060500-aaaa"}),
        baseline_runs=frozenset({"20261126-000000-bbbb"}),
        run_starts={"20261127-060500-aaaa": LATER},
        frozen_at=FROZEN,
    )
    return replace(base, **changes)


def test_every_pass_line_holding_is_a_pass() -> None:
    verdict = decide(rule(), evidence())

    assert verdict.result == "pass"
    assert verdict.metrics["paired_f3_delta"] == 0.08


def test_every_fail_line_holding_is_a_fail() -> None:
    assert decide(rule(), evidence(reader=reader(delta=-0.09))).result == "fail"


def test_a_value_between_the_lines_is_none() -> None:
    verdict = decide(rule(), evidence(reader=reader(delta=0.01)))

    assert verdict.result == "none"


@pytest.mark.parametrize("delta", [0.05, -0.05])
def test_a_value_equal_to_its_line_is_no_verdict(delta: float) -> None:
    assert decide(rule(), evidence(reader=reader(delta=delta))).result == "none"


def test_an_app_below_its_floor_fails_even_when_the_pass_line_holds() -> None:
    apps = {"vampi": {"f3_delta": -0.2}, "crm-saas": {"f3_delta": 0.3}}

    verdict = decide(rule(), evidence(reader=reader(delta=0.2, per_app=apps)))

    assert verdict.result == "fail"
    assert any("'vampi'" in reason and "f3_delta > -0.1" in reason for reason in verdict.reasons)


def test_an_app_exactly_on_its_floor_is_no_verdict() -> None:
    apps = {"vampi": {"f3_delta": -0.10}, "crm-saas": {"f3_delta": 0.3}}

    verdict = decide(rule(), evidence(reader=reader(per_app=apps)))

    assert verdict.result == "none"
    assert any("'vampi'" in reason and "floor" in reason for reason in verdict.reasons)


@pytest.mark.parametrize(
    ("operator", "below", "equal", "above"),
    [(">", -0.2, -0.1, 0.0), ("<", 0.7, 0.5, 0.3)],
)
def test_a_floor_fails_below_is_no_verdict_on_the_line_and_is_passed_above(
    operator: Operator, below: float, equal: float, above: float
) -> None:
    floor = rule(floors=(Line("f3_delta", operator, equal),))

    def result(vampi: float, crm: float) -> str:
        apps = {"vampi": {"f3_delta": vampi}, "crm-saas": {"f3_delta": crm}}
        return decide(floor, evidence(reader=reader(per_app=apps))).result

    assert result(below, above) == "fail"
    assert result(equal, above) == "none"
    assert result(above, above) == "pass"
    assert result(equal, below) == "fail", "an app below the floor fails whatever the others are"
    assert result(above, equal) == "none"


def test_a_rule_without_fail_lines_never_fails_by_lines() -> None:
    verdict = decide(rule(fail_lines=()), evidence(reader=reader(delta=-0.5)))

    assert verdict.result == "none"


def test_a_rule_without_a_pass_line_is_always_none() -> None:
    verdict = decide(rule(pass_lines=(), fail_lines=()), evidence())

    assert verdict.result == "none"
    assert any("no pass line" in reason for reason in verdict.reasons)


def test_pass_and_fail_lines_that_both_hold_are_none() -> None:
    both = rule(
        pass_lines=(Line("paired_f3_delta", ">", 0.0),),
        fail_lines=(Line("paired_f3_delta", ">", -1.0),),
    )

    verdict = decide(both, evidence())

    assert verdict.result == "none"
    assert any("contradicts" in reason for reason in verdict.reasons)


@pytest.mark.parametrize(
    ("changes", "mention"),
    [
        ({"integrity": ("The comment was edited after the freeze.",)}, "edited"),
        ({"unfinished": ("r2-vampi",)}, "r2-vampi is not finished"),
        ({"lost": ("r3-vampi",)}, "r3-vampi was lost"),
        ({"reader": "The reader failed with exit code 1."}, "reader failed"),
        ({"reader": reader(runs=("20261127-060500-zzzz",))}, "20261127-060500-zzzz"),
        ({"run_starts": {"20261127-060500-aaaa": FROZEN}}, "not later than the freeze"),
        ({"run_starts": {"20261127-060500-aaaa": None}}, "no start time"),
        ({"reader": reader(per_app={"vampi": {"f3_delta": 0.1}})}, "'crm-saas' is missing"),
    ],
)
def test_each_reason_for_none_is_named(changes: dict[str, Any], mention: str) -> None:
    verdict = decide(rule(), evidence(**changes))

    assert verdict.result == "none"
    assert any(mention in reason for reason in verdict.reasons), verdict.reasons


def test_a_metric_the_reader_did_not_print_is_none() -> None:
    verdict = decide(rule(), evidence(reader=ReaderOutput({}, {}, ())))

    assert verdict.result == "none"
    assert any("'paired_f3_delta'" in reason for reason in verdict.reasons)


def test_a_baseline_run_is_allowed_in_the_readers_runs() -> None:
    verdict = decide(rule(), evidence(reader=reader(runs=("20261126-000000-bbbb",))))

    assert verdict.result == "pass"


def test_without_floors_an_app_missing_from_per_app_does_not_matter() -> None:
    verdict = decide(rule(floors=(), no_floor="one app"), evidence(reader=reader(per_app={})))

    assert verdict.result == "pass"


def test_the_reader_output_is_the_json_object_on_the_last_line() -> None:
    line = json.dumps({"metrics": {"a": 1}, "per_app": {"x": {"b": 2.5}}, "runs": ["r"]})

    parsed = parse_reader_output("some table\nanother line\n" + line + "\n")

    assert parsed == ReaderOutput({"a": 1.0}, {"x": {"b": 2.5}}, ("r",))


@pytest.mark.parametrize(
    "stdout",
    ["", "not json\n", "[1, 2]\n", '{"metrics": {"a": "x"}, "runs": []}\n', '{"runs": []}\n'],
)
def test_a_last_line_that_is_not_the_expected_object_is_a_reason(stdout: str) -> None:
    assert isinstance(parse_reader_output(stdout), str)


def test_a_manifest_survives_json() -> None:
    parsed = parse_rule(EXAMPLE)
    assert isinstance(parsed, RoundRule)
    manifest = Manifest(
        name=parsed.name,
        issue=parsed.issue,
        comment_id=11,
        comment_url="https://example.test/c/11",
        frozen_at="2026-11-27T06:00:00Z",
        body_sha256="ab",
        files={"read.py": "cd"},
        rule=parsed,
        slots=make_slots(parsed),
    )
    changed = manifest.with_slot(manifest.slots[0].with_changes(state=SlotState.DONE, exit_code=1))

    assert manifest_from_json(manifest_to_json(changed)) == changed


def test_the_slots_of_a_rule_are_one_for_each_round_and_app() -> None:
    slots = make_slots(rule())

    assert [slot.id for slot in slots][:3] == ["r1-vampi", "r1-crm-saas", "r2-vampi"]
    assert len(slots) == 6
    assert slots[0].arguments[:3] == ("run", "start", "vampi")


def test_a_bench_slot_gets_the_label_filled_in_and_passed_on() -> None:
    bench = rule(command=("bench", "scan", "{app}"), label="x-{round}", rounds=2)

    slots = make_slots(bench)

    assert slots[2].arguments == ("bench", "scan", "vampi", "--label", "x-2")
    assert slots[2].label == "x-2"


def test_a_rule_without_apps_has_one_slot_for_each_round() -> None:
    slots = make_slots(rule(apps=None, command=("run", "start", "p", "--budget", "1"), rounds=2))

    assert [slot.id for slot in slots] == ["r1", "r2"]
