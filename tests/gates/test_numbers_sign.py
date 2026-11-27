import pytest

from devgates.numbers import measured, unsourced

MINUS = chr(0x2212)


def found(text: str) -> list[str]:
    return [number.text for number in measured(text)]


def missing(body: str, source: str) -> list[str]:
    return [number.text for number in unsourced(body, {"out": source})]


@pytest.mark.parametrize(
    "line",
    [
        "-0.009",
        "delta -0.009",
        "delta (-0.009)",
        "delta [-0.009]",
        "delta {-0.009}",
        "delta=-0.009",
        "delta `-0.009`",
        'delta "-0.009"',
        "delta **-0.009**",
        "| delta | -0.009 |",
        "|-0.009|",
    ],
)
def test_a_minus_that_stands_directly_before_a_number_belongs_to_it(line: str) -> None:
    assert found(line) == ["-0.009"]


@pytest.mark.parametrize(
    ("line", "number"),
    [
        ('floors: [[f3_delta,">",-0.1]]', "-0.1"),
        ("deltas: [0.2,-0.05]", "-0.05"),
        ("delta,-5.2%", "-5.2%"),
        ("cost,-$3.50", "-$3.50"),
    ],
)
def test_a_minus_directly_after_a_comma_belongs_to_the_number(line: str, number: str) -> None:
    assert number in found(line)


def test_a_setting_spelled_with_a_minus_after_a_comma_is_held_by_its_declared_text() -> None:
    assert missing('floors: [[f3_delta,">",-0.1]]', "-0.1") == []


def test_a_minus_sign_belongs_to_a_percent_and_to_a_dollar_amount() -> None:
    assert found("recall -5.2% and -$3.50") == ["-5.2%", "-$3.50"]


def test_the_unicode_minus_belongs_to_the_number_too() -> None:
    assert found(f"delta {MINUS}0.009") == [f"{MINUS}0.009"]


@pytest.mark.parametrize(
    "line",
    [
        "0.221-0.232",
        "from 0.221 to 0.232",
        "run-0.5",
        "n169-base-0.5",
        "2026-11-27 0.5",
        "12-0.5%",
    ],
)
def test_a_hyphen_between_numbers_or_in_a_word_is_not_a_sign(line: str) -> None:
    assert not any(text.startswith(("-", MINUS)) for text in found(line))


def test_a_range_gives_two_unsigned_numbers() -> None:
    assert found("F3 0.221-0.232") == ["0.221", "0.232"]


def test_a_negative_number_is_sourced_only_by_the_same_negative_number() -> None:
    assert missing("delta -0.009", "delta -0.009") == []
    assert missing("delta -0.009", "delta 0.009") == ["-0.009"]
    assert missing("delta -0.009", "delta +0.009") == ["-0.009"]


def test_a_positive_number_is_not_sourced_by_a_negative_one() -> None:
    assert missing("delta +0.009", "delta -0.009") == ["0.009"]
    assert missing("delta 0.009", "delta -0.009") == ["0.009"]


def test_a_plus_sign_and_no_sign_are_the_same_number() -> None:
    assert missing("delta +0.009", "delta 0.009") == []
    assert missing("delta 0.009", "delta +0.009") == []
    assert missing("delta +0.009", "delta +0.009") == []


def test_the_unicode_minus_and_the_ascii_minus_are_the_same_sign() -> None:
    assert missing(f"delta {MINUS}0.009", "delta -0.009") == []
    assert missing("delta -0.009", f"delta {MINUS}0.009") == []
    assert missing(f"delta {MINUS}0.009", "delta 0.009") == [f"{MINUS}0.009"]


def test_a_negative_percent_and_dollar_amount_keep_their_sign_when_sourced() -> None:
    assert missing("recall -5.2%", "recall 5.2%") == ["-5.2%"]
    assert missing("recall -5.2%", "recall -5.2%") == []
    assert missing("saved -$3.50", "saved $3.50") == ["-$3.50"]
    assert missing("saved -$3.50", "saved -$3.50") == []


def test_a_number_of_a_range_is_sourced_by_the_unsigned_number() -> None:
    assert missing("0.221-0.232", "F3 0.221 and 0.232") == []
