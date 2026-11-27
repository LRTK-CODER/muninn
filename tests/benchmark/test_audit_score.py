import pytest

from benchmark_support import entry, vulnerability_case
from benchmarks.audit.score import (
    Item,
    PlaceCounts,
    audit_items,
    finding_items,
    score_places,
    score_sink,
)
from muninn.core.results import Finding, Findings


def item(*places: tuple[str, int], sink: tuple[str, int] | None = None) -> Item:
    return Item(sink=sink, places=places)


def counts(*entries: dict[str, object], items: list[Item]) -> PlaceCounts:
    return score_places(vulnerability_case(*entries).answers.findings, items)


def by_sink(*entries: dict[str, object], items: list[Item]) -> PlaceCounts:
    return score_sink(vulnerability_case(*entries).answers.findings, items)


def test_a_record_with_a_place_inside_an_answer_is_right_and_the_answer_is_found() -> None:
    result = counts(
        entry("v1", start=20, end=25),
        items=[
            item(
                ("app.py", 22),
            )
        ],
    )

    assert (result.items, result.right, result.wrong, result.withheld) == (1, 1, 0, 0)
    assert (result.answers, result.found) == (1, 1)


def test_the_files_are_compared_after_normalizing_them() -> None:
    result = counts(
        entry("v1", "app.py", start=20),
        items=[
            item(
                ("./app.py", 20),
            )
        ],
    )

    assert result.right == 1, "a leading ./ must not hide the answer"


@pytest.mark.parametrize(("line", "right"), [(10, 1), (9, 0), (30, 1), (31, 0)])
def test_a_place_ten_lines_from_the_answer_counts_and_eleven_does_not(
    line: int, right: int
) -> None:
    result = counts(
        entry("v1", start=20),
        items=[
            item(
                ("app.py", line),
            )
        ],
    )

    assert result.right == right, f"line {line} against an answer at line 20"
    assert result.found == right


def test_another_file_does_not_count_even_on_the_same_line() -> None:
    result = counts(
        entry("v1", "shop/app.py", start=20),
        items=[
            item(
                ("app.py", 20),
            )
        ],
    )

    assert (result.right, result.wrong, result.found) == (0, 1, 0)


def test_one_record_with_places_in_two_answers_finds_both_and_is_one_right_item() -> None:
    result = counts(
        entry("v1", start=20), entry("v2", start=200), items=[item(("app.py", 20), ("app.py", 200))]
    )

    assert (result.items, result.right) == (1, 1)
    assert (result.answers, result.found) == (2, 2)


def test_two_records_on_one_answer_are_two_right_items_and_one_found_answer() -> None:
    result = counts(
        entry("v1", start=20),
        items=[
            item(
                ("app.py", 20),
            ),
            item(
                ("app.py", 22),
            ),
        ],
    )

    assert (result.right, result.found) == (2, 1)


def test_a_record_that_touches_only_a_trap_is_wrong() -> None:
    result = counts(
        entry("v1", start=20),
        entry("t1", start=100, vulnerable=False),
        items=[
            item(
                ("app.py", 100),
            )
        ],
    )

    assert (result.right, result.wrong, result.found) == (0, 1, 0)
    assert result.answers == 1, "a trap is not an answer to find"


def test_a_record_that_touches_nothing_is_wrong() -> None:
    result = counts(
        entry("v1", start=20),
        items=[
            item(
                ("app.py", 500),
            ),
            item(),
        ],
    )

    assert (result.items, result.right, result.wrong) == (2, 0, 2)


def test_a_record_that_touches_only_an_answer_that_is_not_scored_is_withheld() -> None:
    result = counts(
        entry("v1", start=20),
        entry("w1", start=300, scoring="non_scoring"),
        items=[
            item(
                ("app.py", 20),
            ),
            item(
                ("app.py", 300),
            ),
            item(
                ("app.py", 500),
            ),
        ],
    )

    assert (result.items, result.right, result.wrong, result.withheld) == (3, 1, 1, 1)
    assert result.precision == 0.5, "the withheld record is not in the precision"
    assert result.answers == 1, "an answer that is not scored is not counted"


def test_the_recall_is_also_given_for_each_kind_of_answer() -> None:
    result = counts(
        entry("v1", start=20, cwes=("CWE-89",)),
        entry("v2", start=60, cwes=("CWE-89",)),
        entry("h1", start=100, cwes=("CWE-798",)),
        entry("h2", start=150, cwes=("CWE-798",)),
        entry("h3", start=200, cwes=("CWE-798",)),
        items=[
            item(
                ("app.py", 20),
            ),
            item(
                ("app.py", 100),
            ),
            item(
                ("app.py", 150),
            ),
        ],
    )

    assert (result.answers, result.found) == (5, 3)
    assert (result.answers_hardening, result.found_hardening) == (3, 2)
    assert result.recall == 3 / 5
    assert result.recall_findings == 1 / 2
    assert result.recall_hardening == 2 / 3


def test_the_scores_follow_the_counts() -> None:
    result = counts(
        entry("v1", start=20),
        entry("v2", start=60),
        items=[
            item(
                ("app.py", 20),
            ),
            item(
                ("app.py", 500),
            ),
            item(
                ("app.py", 600),
            ),
            item(
                ("app.py", 700),
            ),
        ],
    )

    assert result.recall == 0.5
    assert result.precision == 0.25
    assert result.f3 == pytest.approx(10 * 0.25 * 0.5 / (9 * 0.25 + 0.5))


def test_the_recall_is_none_and_the_f3_is_zero_when_wrong_items_meet_no_answer() -> None:
    result = counts(items=[item(("app.py", 20))])

    assert result.answers == 0
    assert result.recall is None
    assert result.f3 == 0, "a wrong item and no answer is a false positive, not an undefined F3"
    assert result.recall_findings is None
    assert result.recall_hardening is None


def test_no_items_leave_the_precision_empty_and_the_f3_zero_when_there_are_answers() -> None:
    result = counts(entry("v1"), items=[])

    assert result.recall == 0
    assert result.precision is None
    assert result.f3 == 0, "an answer that nothing found is a false negative"


def test_the_f3_is_undefined_only_without_answers_and_without_right_or_wrong_items() -> None:
    assert counts(items=[]).f3 is None
    assert by_sink(items=[]).f3 is None
    withheld = [item(("app.py", 20), sink=("app.py", 20))]
    assert counts(entry("held", scoring="non_scoring"), items=withheld).f3 is None
    assert by_sink(entry("held", scoring="non_scoring"), items=withheld).f3 is None


def test_a_complete_miss_has_an_f3_of_zero_in_both_readings() -> None:
    missed = [item(("app.py", 500), sink=("app.py", 500))]

    assert counts(entry("v1"), items=missed).f3 == 0
    assert by_sink(entry("v1"), items=missed).f3 == 0


@pytest.mark.parametrize(
    ("tp", "fn", "fp"), [(1, 0, 0), (1, 2, 3), (3, 1, 0), (2, 5, 7), (4, 0, 9), (1, 9, 1)]
)
def test_the_f3_by_sink_is_the_f3_of_the_product_scorer(tp: int, fn: int, fp: int) -> None:
    result = PlaceCounts(right=tp, wrong=fp, answers=tp + fn, found=tp, items=tp + fp)

    assert result.f3 == pytest.approx(10 * tp / (10 * tp + 9 * fn + fp))


def test_the_counts_of_several_cases_add() -> None:
    first = counts(
        entry("v1", start=20),
        items=[
            item(
                ("app.py", 20),
            ),
            item(
                ("app.py", 500),
            ),
        ],
    )
    second = counts(
        entry("h1", cwes=("CWE-798",)),
        items=[
            item(
                ("app.py", 20),
            )
        ],
    )

    total = PlaceCounts.total([first, second])

    assert (total.items, total.right, total.wrong) == (3, 2, 1)
    assert (total.answers, total.found) == (2, 2)
    assert (total.answers_hardening, total.found_hardening) == (1, 1)
    assert PlaceCounts.total([]) == PlaceCounts()


def test_audit_items_take_the_trace_and_the_evidence_of_the_counted_records() -> None:
    records: list[object] = [
        {
            "verdict": "confirmed",
            "trace": [{"file": "a.py", "line": 3}, {"file": "./b.py", "line": 9}],
            "evidence": [{"file": "b.py", "line": 9}, {"file": "c.py", "line": 1}],
        },
        {"verdict": "needs_validation", "trace": [{"file": "d.py", "line": 4}], "evidence": []},
        {"verdict": "rejected", "trace": [{"file": "e.py", "line": 5}], "evidence": []},
        {"trace": [{"file": "f.py", "line": 6}]},
        "not a record",
    ]

    assert [found.places for found in audit_items(records)] == [
        (("a.py", 3), ("b.py", 9), ("c.py", 1)),
        (("d.py", 4),),
    ]


def test_an_entry_of_a_record_without_a_usable_place_is_left_out_of_its_places() -> None:
    records: list[object] = [
        {
            "verdict": "confirmed",
            "trace": [{"file": "a.py", "line": 3}, {"file": "b.py"}, {"line": 2}, 7, None],
            "evidence": [{"file": "c.py", "line": "x"}, {"file": "d.py", "line": True}],
        }
    ]

    assert [found.places for found in audit_items(records)] == [(("a.py", 3),)]


def test_the_sink_of_an_audit_record_is_the_last_usable_entry_of_its_trace() -> None:
    records: list[object] = [
        {
            "verdict": "confirmed",
            "trace": [
                {"file": "a.py", "line": 3},
                {"file": "./b.py", "line": 9},
                {"file": "c.py"},
                None,
            ],
            "evidence": [{"file": "d.py", "line": 1}],
        }
    ]

    [found] = audit_items(records)

    assert found.sink == ("b.py", 9)
    assert found.places == (("a.py", 3), ("b.py", 9), ("d.py", 1))


def test_the_sink_of_a_record_without_a_trace_is_its_first_usable_evidence_entry() -> None:
    records: list[object] = [
        {
            "verdict": "needs_validation",
            "trace": [],
            "evidence": [
                {"file": "x.py"},
                {"file": "d.py", "line": 1},
                {"file": "e.py", "line": 2},
            ],
        },
        {
            "verdict": "needs_validation",
            "trace": [{"line": 4}],
            "evidence": [{"file": "f.py", "line": 6}],
        },
        {"verdict": "needs_validation"},
    ]

    sinks = [found.sink for found in audit_items(records)]

    assert sinks == [("d.py", 1), ("f.py", 6), None]


def test_the_sink_of_a_finding_is_its_location() -> None:
    findings = Findings(
        findings=[
            Finding.model_validate(
                {
                    "title": "A finding",
                    "kind": "sql_injection",
                    "cwe": 89,
                    "location": {"file": "./a.py", "line": 7},
                    "endpoint": None,
                    "reason": "test",
                    "evidence": [{"file": "b.py", "line": 2}],
                }
            )
        ]
    )

    [found] = finding_items(findings)

    assert found.sink == ("a.py", 7)
    assert found.places == (("a.py", 7), ("b.py", 2))


def test_a_sink_inside_an_answer_is_right_and_the_answer_is_found_by_sink() -> None:
    result = by_sink(
        entry("v1", start=20, end=25), items=[item(("app.py", 22), sink=("app.py", 22))]
    )

    assert (result.items, result.right, result.wrong, result.withheld) == (1, 1, 0, 0)
    assert (result.answers, result.found) == (1, 1)


@pytest.mark.parametrize(("line", "right"), [(10, 1), (9, 0), (30, 1), (31, 0)])
def test_a_sink_ten_lines_from_the_answer_counts_and_eleven_does_not(line: int, right: int) -> None:
    result = by_sink(entry("v1", start=20), items=[item(("app.py", line), sink=("app.py", line))])

    assert (result.right, result.found) == (right, right), f"sink at line {line}, answer at 20"


def test_the_sink_is_compared_after_normalizing_its_file() -> None:
    result = by_sink(entry("v1", "app.py", start=20), items=[item(sink=("./app.py", 20))])

    assert result.right == 1


def test_two_records_with_sinks_in_one_answer_are_one_right_and_one_wrong() -> None:
    result = by_sink(
        entry("v1", start=20),
        items=[item(sink=("app.py", 20)), item(sink=("app.py", 22))],
    )

    assert (result.right, result.wrong, result.found) == (1, 1, 1)


def test_a_second_record_takes_the_next_open_answer_near_its_sink() -> None:
    result = by_sink(
        entry("v1", start=20),
        entry("v2", start=25),
        items=[item(sink=("app.py", 22)), item(sink=("app.py", 22))],
    )

    assert (result.right, result.wrong, result.found) == (2, 0, 2)


def test_a_sink_in_a_trap_is_wrong() -> None:
    result = by_sink(
        entry("v1", start=20),
        entry("t1", start=100, vulnerable=False),
        items=[item(sink=("app.py", 100))],
    )

    assert (result.right, result.wrong, result.found) == (0, 1, 0)
    assert result.answers == 1, "a trap is not an answer to find"


def test_a_vulnerable_answer_is_taken_before_a_trap_that_the_sink_also_hits() -> None:
    result = by_sink(
        entry("t1", start=20, vulnerable=False),
        entry("v1", start=24),
        items=[item(sink=("app.py", 22))],
    )

    assert (result.right, result.wrong, result.found) == (1, 0, 1)


def test_a_trap_that_an_earlier_record_took_is_not_taken_again() -> None:
    result = by_sink(
        entry("t1", start=100, vulnerable=False),
        items=[item(sink=("app.py", 100)), item(sink=("app.py", 100))],
    )

    assert (result.wrong, result.withheld) == (2, 0)


def test_a_sink_that_hits_only_an_answer_that_is_not_scored_is_withheld() -> None:
    result = by_sink(
        entry("v1", start=20),
        entry("w1", start=300, scoring="non_scoring"),
        items=[
            item(sink=("app.py", 20)),
            item(sink=("app.py", 300)),
            item(sink=("app.py", 500)),
        ],
    )

    assert (result.items, result.right, result.wrong, result.withheld) == (3, 1, 1, 1)
    assert result.precision == 0.5, "the withheld record is not in the precision"
    assert result.answers == 1


def test_a_record_whose_sink_misses_and_whose_other_place_hits_is_wrong_by_sink_only() -> None:
    entries = (entry("v1", start=20),)
    near = item(("app.py", 20), ("app.py", 500), sink=("app.py", 500))

    sink_reading = by_sink(*entries, items=[near])
    place_reading = counts(*entries, items=[near])

    assert (sink_reading.right, sink_reading.wrong, sink_reading.found) == (0, 1, 0)
    assert (place_reading.right, place_reading.wrong, place_reading.found) == (1, 0, 1)


def test_a_record_with_no_usable_place_is_wrong_in_both_readings() -> None:
    records: list[object] = [{"verdict": "confirmed", "trace": [{"file": "a.py"}], "evidence": []}]
    items = audit_items(records)

    for result in (by_sink(entry("v1", start=20), items=items), counts(entry("v1"), items=items)):
        assert (result.items, result.right, result.wrong, result.found) == (1, 0, 1, 0)


def test_the_recall_by_sink_is_also_given_for_each_kind_of_answer() -> None:
    result = by_sink(
        entry("v1", start=20, cwes=("CWE-89",)),
        entry("v2", start=60, cwes=("CWE-89",)),
        entry("h1", start=100, cwes=("CWE-798",)),
        entry("h2", start=150, cwes=("CWE-798",)),
        entry("h3", start=200, cwes=("CWE-798",)),
        items=[
            item(sink=("app.py", 20)),
            item(sink=("app.py", 100)),
            item(sink=("app.py", 150)),
        ],
    )

    assert (result.answers, result.found) == (5, 3)
    assert (result.answers_hardening, result.found_hardening) == (3, 2)
    assert result.recall_findings == 1 / 2
    assert result.recall_hardening == 2 / 3


def test_a_whole_number_written_with_a_fraction_part_is_a_line() -> None:
    records: list[object] = [
        {
            "verdict": "confirmed",
            "trace": [{"file": "a.py", "line": 20.0}, {"file": "b.py", "line": 1e2}],
            "evidence": [{"file": "c.py", "line": 7.0}],
        }
    ]

    [found] = audit_items(records)

    assert found.places == (("a.py", 20), ("b.py", 100), ("c.py", 7))
    assert found.sink == ("b.py", 100)
    assert all(type(line) is int for _, line in found.places), "a line is an int"


@pytest.mark.parametrize("line", [20.5, 0.0, -3.0, float("inf"), float("nan"), True, "20"])
def test_a_fraction_a_non_positive_number_a_boolean_and_a_string_are_not_a_line(
    line: object,
) -> None:
    records: list[object] = [
        {"verdict": "confirmed", "trace": [{"file": "a.py", "line": line}], "evidence": []}
    ]

    [found] = audit_items(records)

    assert found.places == ()
    assert found.sink is None
