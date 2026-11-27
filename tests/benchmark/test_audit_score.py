import pytest

from benchmark_support import entry, vulnerability_case
from benchmarks.audit.score import Item, PlaceCounts, audit_items, score_places


def counts(*entries: dict[str, object], items: list[Item]) -> PlaceCounts:
    return score_places(vulnerability_case(*entries).answers.findings, items)


def test_a_record_with_a_place_inside_an_answer_is_right_and_the_answer_is_found() -> None:
    result = counts(entry("v1", start=20, end=25), items=[(("app.py", 22),)])

    assert (result.items, result.right, result.wrong, result.withheld) == (1, 1, 0, 0)
    assert (result.answers, result.found) == (1, 1)


def test_the_files_are_compared_after_normalizing_them() -> None:
    result = counts(entry("v1", "app.py", start=20), items=[(("./app.py", 20),)])

    assert result.right == 1, "a leading ./ must not hide the answer"


@pytest.mark.parametrize(("line", "right"), [(10, 1), (9, 0), (30, 1), (31, 0)])
def test_a_place_ten_lines_from_the_answer_counts_and_eleven_does_not(
    line: int, right: int
) -> None:
    result = counts(entry("v1", start=20), items=[(("app.py", line),)])

    assert result.right == right, f"line {line} against an answer at line 20"
    assert result.found == right


def test_another_file_does_not_count_even_on_the_same_line() -> None:
    result = counts(entry("v1", "shop/app.py", start=20), items=[(("app.py", 20),)])

    assert (result.right, result.wrong, result.found) == (0, 1, 0)


def test_one_record_with_places_in_two_answers_finds_both_and_is_one_right_item() -> None:
    result = counts(
        entry("v1", start=20), entry("v2", start=200), items=[(("app.py", 20), ("app.py", 200))]
    )

    assert (result.items, result.right) == (1, 1)
    assert (result.answers, result.found) == (2, 2)


def test_two_records_on_one_answer_are_two_right_items_and_one_found_answer() -> None:
    result = counts(entry("v1", start=20), items=[(("app.py", 20),), (("app.py", 22),)])

    assert (result.right, result.found) == (2, 1)


def test_a_record_that_touches_only_a_trap_is_wrong() -> None:
    result = counts(
        entry("v1", start=20), entry("t1", start=100, vulnerable=False), items=[(("app.py", 100),)]
    )

    assert (result.right, result.wrong, result.found) == (0, 1, 0)
    assert result.answers == 1, "a trap is not an answer to find"


def test_a_record_that_touches_nothing_is_wrong() -> None:
    result = counts(entry("v1", start=20), items=[(("app.py", 500),), ()])

    assert (result.items, result.right, result.wrong) == (2, 0, 2)


def test_a_record_that_touches_only_an_answer_that_is_not_scored_is_withheld() -> None:
    result = counts(
        entry("v1", start=20),
        entry("w1", start=300, scoring="non_scoring"),
        items=[(("app.py", 20),), (("app.py", 300),), (("app.py", 500),)],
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
        items=[(("app.py", 20),), (("app.py", 100),), (("app.py", 150),)],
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
        items=[(("app.py", 20),), (("app.py", 500),), (("app.py", 600),), (("app.py", 700),)],
    )

    assert result.recall == 0.5
    assert result.precision == 0.25
    assert result.f3 == pytest.approx(10 * 0.25 * 0.5 / (9 * 0.25 + 0.5))


def test_the_scores_are_none_when_there_is_nothing_to_divide() -> None:
    result = counts(items=[(("app.py", 20),)])

    assert result.answers == 0
    assert result.recall is None
    assert result.f3 is None, "with no answers there is no F3"
    assert result.recall_findings is None
    assert result.recall_hardening is None


def test_no_items_leave_the_precision_and_the_f3_empty() -> None:
    result = counts(entry("v1"), items=[])

    assert result.recall == 0
    assert result.precision is None
    assert result.f3 is None


def test_the_counts_of_several_cases_add() -> None:
    first = counts(entry("v1", start=20), items=[(("app.py", 20),), (("app.py", 500),)])
    second = counts(entry("h1", cwes=("CWE-798",)), items=[(("app.py", 20),)])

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

    assert audit_items(records) == [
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

    assert audit_items(records) == [(("a.py", 3),)]
