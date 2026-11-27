from devgates.numbers import Measured, Origin, trace, unsourced


def missing(body: str, **sources: str) -> list[str]:
    return [number.text for number in unsourced(body, sources)]


def test_a_number_that_a_source_holds_with_the_same_digits_is_sourced() -> None:
    assert missing("F3 0.221", out="found 51/247  recall 20.6%  precision 59.3%  F3 0.221") == []
    assert missing("recall 20.6%", out="recall 20.6%") == []
    assert missing("spent $8.45", out="$8.45 in total") == []


def test_a_number_that_no_source_holds_is_unsourced() -> None:
    assert missing("F3 0.232", out="F3 0.221") == ["0.232"]


def test_a_text_with_no_source_has_every_measured_number_unsourced() -> None:
    assert [number.text for number in unsourced("F3 0.221 and 3 of 15", {})] == [
        "0.221",
        "3 of 15",
    ]


def test_a_ratio_is_sourced_by_the_same_two_integers_in_the_other_spelling() -> None:
    assert missing("3 of 15", out="found 3/15") == []
    assert missing("found 51/247", out="51 of 247 answers") == []
    assert missing("3 out of 15", out="3/15") == []


def test_a_ratio_with_other_integers_is_unsourced() -> None:
    assert missing("3 of 15", out="found 3/16") == ["3 of 15"]
    assert missing("3 of 15", out="found 15/3") == ["3 of 15"]
    assert missing("3 of 15", out="found 3 and 15") == ["3 of 15"]


def test_a_rounded_decimal_is_unsourced() -> None:
    assert missing("F3 0.22", out="F3 0.221") == ["0.22"]
    assert missing("F3 0.2", out="F3 0.221") == ["0.2"]


def test_a_decimal_with_a_dropped_trailing_zero_is_unsourced() -> None:
    assert missing("F3 0.76", out="F3 0.760") == ["0.76"]
    assert missing("F3 0.760", out="F3 0.76") == ["0.760"]


def test_a_rounded_percent_is_unsourced() -> None:
    assert missing("recall 21%", out="recall 20.6%") == ["21%"]
    assert missing("recall 20.6%", out="recall 21%") == ["20.6%"]


def test_a_rounded_dollar_amount_is_unsourced() -> None:
    assert missing("cost $8", out="cost $8.45") == ["$8"]
    assert missing("cost $8.5", out="cost $8.45") == ["$8.5"]
    assert missing("cost $8.45", out="cost $8.4") == ["$8.45"]


def test_a_percent_that_only_a_bare_decimal_would_match_is_unsourced() -> None:
    assert missing("precision 57.7%", out="precision 57.7") == ["57.7%"]
    assert missing("precision 0.577", out="precision 57.7%") == ["0.577"]
    assert missing("precision 57.7", out="precision 57.7%") == ["57.7"]


def test_a_dollar_amount_and_a_bare_decimal_are_not_the_same_number() -> None:
    assert missing("cost $8.45", out="cost 8.45") == ["$8.45"]
    assert missing("cost 8.45", out="cost $8.45") == ["8.45"]


def test_a_number_whose_digits_appear_only_inside_a_longer_number_is_unsourced() -> None:
    assert missing("F3 0.22", out="score 10.221") == ["0.22"]
    assert missing("F3 0.22", out="score 0.221") == ["0.22"]
    assert missing("F3 0.221", out="score 10.221") == ["0.221"]
    assert missing("rate 7.7%", out="rate 57.7% and 7.75%") == ["7.7%"]
    assert missing("cost $8.4", out="cost $8.45 and $18.4") == ["$8.4"]


def test_a_number_inside_a_version_or_a_path_of_a_source_does_not_source_anything() -> None:
    assert missing("F3 0.167", out="codex 0.167.0") == ["0.167"]
    assert missing("F3 0.5", out="see .audit/round-0.5/out.txt") == ["0.5"]


def test_a_decimal_in_a_thousands_spelling_is_the_same_as_without_commas() -> None:
    assert missing("1,234.5 tokens", out="1234.5 tokens") == []


def test_numbers_that_are_not_measured_need_no_source() -> None:
    body = "On 2026-11-27 run 20261127-051219-0350 stopped (#313) on codex 0.167.0 after 27 runs"

    assert missing(body, out="nothing") == []


def test_each_occurrence_of_an_unsourced_number_is_given() -> None:
    assert missing("F3 0.5, then F3 0.5 again", out="F3 0.4") == ["0.5", "0.5"]


def test_trace_tells_the_body_line_and_the_source_line_of_each_number() -> None:
    body = "heading\nfound 51/247  F3 0.221\n\nspent $0.16"
    sources = {
        "read.txt": "preamble\nfound 51 of 247\nF3 0.221",
        "costs.tsv": "header\nrun\t$0.16",
    }

    traced = trace(body, sources)

    assert [(item.number.text, item.line, item.origin) for item in traced] == [
        ("51/247", 2, Origin("read.txt", 2)),
        ("0.221", 2, Origin("read.txt", 3)),
        ("$0.16", 4, Origin("costs.tsv", 2)),
    ]


def test_trace_gives_none_as_the_origin_of_an_unsourced_number() -> None:
    traced = trace("F3 0.9\nF3 0.221", {"out": "F3 0.221"})

    assert [(item.number.text, item.line, item.origin) for item in traced] == [
        ("0.9", 1, None),
        ("0.221", 2, Origin("out", 1)),
    ]


def test_trace_names_the_first_source_that_holds_the_number_in_the_order_given() -> None:
    sources = {"b.txt": "F3 0.221 here", "a.txt": "F3 0.221 too"}

    [only] = trace("F3 0.221", sources)

    assert only.origin == Origin("b.txt", 1)


def test_trace_names_the_first_line_of_a_source_that_holds_the_number() -> None:
    [only] = trace("F3 0.221", {"out": "x\nF3 0.221\nF3 0.221"})

    assert only.origin == Origin("out", 2)


def test_unsourced_gives_the_numbers_that_trace_gave_no_origin() -> None:
    assert unsourced("F3 0.9 and 3 of 15", {"out": "3/15"}) == [Measured("decimal", "0.9")]
