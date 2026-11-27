import pytest

from devgates.numbers import Measured, locate, measured


def found(text: str) -> list[tuple[str, str]]:
    return [(number.kind, number.text) for number in measured(text)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("F3 0.221", ["0.221"]),
        ("0.760, 0.774, 0.780", ["0.760", "0.774", "0.780"]),
        ("moved from 14.7 to 9.25", ["14.7", "9.25"]),
        ("the F3 was 0.221.", ["0.221"]),
        ("(0.221)", ["0.221"]),
        ("**0.221**", ["0.221"]),
        ("| 0.671~0.719 |", ["0.671", "0.719"]),
        ("a delta of -0.009 and +0.012", ["-0.009", "0.012"]),
        ("took 14.7s over 2.5x the time", ["14.7", "2.5"]),
        ("1,234.5 tokens", ["1,234.5"]),
        ("the pair 0.1,0.2", ["0.1", "0.2"]),
    ],
)
def test_a_decimal_is_found_with_its_exact_text(text: str, expected: list[str]) -> None:
    assert found(text) == [("decimal", digits) for digits in expected]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("precision 57.7%", ["57.7%"]),
        ("recall 73%", ["73%"]),
        ("recall 20.6%  precision 59.3%", ["20.6%", "59.3%"]),
        ("(62%)", ["62%"]),
        ("**100%**", ["100%"]),
        ("between 35-45% of them", ["45%"]),
    ],
)
def test_a_percent_is_found_with_its_exact_text(text: str, expected: list[str]) -> None:
    assert found(text) == [("percent", digits) for digits in expected]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("costs $8.45", ["$8.45"]),
        ("a cap of $30", ["$30"]),
        ("$0.16 (subscription, API list price)", ["$0.16"]),
        ("spent $16.32 so far, $0.66 later", ["$16.32", "$0.66"]),
        ("at $0.16/run", ["$0.16"]),
        ("$1,234.50", ["$1,234.50"]),
        ("(~$5)", ["$5"]),
    ],
)
def test_a_dollar_amount_is_found_with_its_exact_text(text: str, expected: list[str]) -> None:
    assert found(text) == [("dollars", amount) for amount in expected]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("3 of 15", ["3 of 15"]),
        ("found 51/247", ["51/247"]),
        ("(9/15)", ["9/15"]),
        ("10 of 15 and 12 of 15", ["10 of 15", "12 of 15"]),
        ("3 out of 15", ["3 out of 15"]),
        ("3 of\t15", ["3 of\t15"]),
    ],
)
def test_a_ratio_is_found_with_its_exact_text(text: str, expected: list[str]) -> None:
    assert found(text) == [("ratio", ratio) for ratio in expected]


def test_a_ratio_in_either_spelling_is_the_same_number() -> None:
    assert Measured("ratio", "3 of 15") == Measured("ratio", "3/15")
    assert hash(Measured("ratio", "3 of 15")) == hash(Measured("ratio", "3/15"))
    assert Measured("ratio", "3 of 15") != Measured("ratio", "15 of 3")
    assert Measured("ratio", "3 of 15") != Measured("ratio", "3 of 16")


def test_a_ratio_with_a_leading_zero_is_the_same_number() -> None:
    assert Measured("ratio", "03/15") == Measured("ratio", "3/15")


def test_other_kinds_are_the_same_only_with_the_same_text() -> None:
    assert Measured("decimal", "0.221") == Measured("decimal", "0.221")
    assert Measured("decimal", "0.22") != Measured("decimal", "0.221")
    assert Measured("percent", "57.7%") != Measured("decimal", "57.7")
    assert Measured("dollars", "$8.45") != Measured("decimal", "8.45")


def test_a_score_line_of_a_result_comment_gives_its_four_numbers_in_order() -> None:
    line = "found 51/247  recall 20.6%  precision 59.3%  F3 0.221"

    assert found(line) == [
        ("ratio", "51/247"),
        ("percent", "20.6%"),
        ("percent", "59.3%"),
        ("decimal", "0.221"),
    ]


def test_a_percent_is_not_also_a_decimal_and_a_dollar_amount_is_not_also_a_decimal() -> None:
    assert found("57.7% and $8.45") == [("percent", "57.7%"), ("dollars", "$8.45")]


def test_a_text_with_no_number_gives_nothing() -> None:
    assert measured("The run stopped. Nothing to report.") == []
    assert measured("") == []


def test_locate_gives_the_line_of_each_number_counted_from_one() -> None:
    text = "heading\n\nfound 51/247  F3 0.221\nno number\n| $0.16 |"

    assert [(place.line, place.number.text) for place in locate(text)] == [
        (3, "51/247"),
        (3, "0.221"),
        (5, "$0.16"),
    ]


def test_a_number_is_found_on_the_line_it_stands_on_in_a_text_with_crlf_endings() -> None:
    text = "first\r\nF3 0.221\r\n"

    assert [(place.line, place.number.text) for place in locate(text)] == [(2, "0.221")]
