import pytest

from devgates.numbers import measured, unsourced


def found(text: str) -> list[tuple[str, str]]:
    return [(number.kind, number.text) for number in measured(text)]


def missing(body: str, source: str) -> list[str]:
    return [number.text for number in unsourced(body, {"out": source})]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("recall 1,234%", [("percent", "1,234%")]),
        ("recall 1,234.5%", [("percent", "1,234.5%")]),
        ("recall 12,345,678%", [("percent", "12,345,678%")]),
        ("found 3/1,000", [("ratio", "3/1,000")]),
        ("found 1,000/3", [("ratio", "1,000/3")]),
        ("found 3 of 1,000", [("ratio", "3 of 1,000")]),
        ("found 1,200 out of 3,400", [("ratio", "1,200 out of 3,400")]),
    ],
)
def test_a_percent_and_a_ratio_with_commas_are_found_whole(
    text: str, expected: list[tuple[str, str]]
) -> None:
    assert found(text) == expected


def test_a_percent_with_commas_is_not_sourced_by_its_last_digits() -> None:
    assert missing("recall 1,234%", "recall 234%") == ["1,234%"]
    assert missing("recall 1,234%", "recall 34%") == ["1,234%"]
    assert missing("recall 1,234%", "recall 1%") == ["1,234%"]


def test_a_percent_with_commas_is_sourced_by_the_same_percent() -> None:
    assert missing("recall 1,234%", "recall 1,234%") == []
    assert missing("recall 1,234%", "recall 1234%") == []
    assert missing("recall 1234%", "recall 1,234%") == []


def test_a_ratio_with_commas_is_not_sourced_by_its_first_digits() -> None:
    assert missing("found 3/1,000", "found 3/1") == ["3/1,000"]
    assert missing("found 3/1,000", "found 3/1000 and 3/100") == []
    assert missing("found 1,000/3", "found 1/3") == ["1,000/3"]
    assert missing("found 3 of 1,000", "found 3 of 1") == ["3 of 1,000"]


def test_a_ratio_with_commas_is_sourced_by_the_same_integers_in_the_other_spelling() -> None:
    assert missing("found 3/1,000", "found 3 of 1,000") == []
    assert missing("found 3/1,000", "found 3 of 1000") == []
    assert missing("found 1,200 out of 3,400", "found 1200/3400") == []


def test_a_list_of_percents_and_ratios_with_a_comma_between_is_still_found() -> None:
    assert found("recall 5,10%") == [("percent", "10%")]
    assert found("found 3/15, 4/20") == [("ratio", "3/15"), ("ratio", "4/20")]
    assert found("found 3/15,4/20") == [("ratio", "3/15"), ("ratio", "4/20")]
