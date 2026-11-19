from io import StringIO

from rich.console import Console

from muninn.cli.history_table import print_history, split_columns

HEADERS = ["Run", "Flow", "Recall", "Note"]
ROWS = [
    ["20261114-153000-aaaa", "scan", "1/2 (50%)", "baseline"],
    ["20261114-153100-bbbb", "scan", "2/2 (100%)", "second try"],
]


def recording(width: int) -> Console:
    return Console(width=width, record=True, file=StringIO())


def test_a_part_that_cannot_fit_is_folded_and_not_cut() -> None:
    note = "x" * 60
    console = recording(40)

    print_history(console, "History", HEADERS, [["run-1", "scan", "1/2 (50%)", note]], ["Run"])

    text = console.export_text()
    assert "…" not in text
    cells = [line.split("│")[-2].strip() for line in text.splitlines() if "x" in line]
    assert "".join(cells) == note


def test_the_continuing_parts_say_which_table_they_continue() -> None:
    console = recording(50)

    print_history(console, "History", HEADERS, ROWS, ["Run"])

    titles = [line.strip() for line in console.export_text().splitlines() if "History" in line]
    assert titles == ["History", "History (continued)"]


WIDE_HEADERS = [f"Column {number}" for number in range(12)]
WIDE_ROWS = [[f"value {number}" for number in range(12)]]


def test_a_table_that_fits_is_not_split() -> None:
    assert split_columns(HEADERS, ROWS, [1], 200) is None


def test_a_split_puts_the_key_columns_first_and_keeps_the_others_in_order() -> None:
    parts = split_columns(WIDE_HEADERS, WIDE_ROWS, [7, 3], 50)

    assert parts is not None
    assert len(parts) > 2
    assert parts[0] == [7, 3]
    assert [column for part in parts[1:] for column in part] == [
        column for column in range(12) if column not in (7, 3)
    ]


def test_a_split_has_no_column_twice_and_none_missing() -> None:
    parts = split_columns(WIDE_HEADERS, WIDE_ROWS, [0, 5], 50)

    assert parts is not None
    assert sorted(column for part in parts for column in part) == list(range(12))


def test_a_wider_console_needs_fewer_parts() -> None:
    narrow = split_columns(WIDE_HEADERS, WIDE_ROWS, [0], 40)
    wide = split_columns(WIDE_HEADERS, WIDE_ROWS, [0], 90)

    assert narrow is not None
    assert wide is not None
    assert len(wide) < len(narrow)


def test_a_column_too_wide_to_fit_alone_gets_its_own_part() -> None:
    rows = [["20261114-153000-aaaa", "scan", "1/2 (50%)", "a note " * 20]]

    parts = split_columns(HEADERS, rows, [2], 50)

    assert parts == [[2], [0, 1], [3]]


SCORE_HEADERS = ["Run", "Case", "Findings", "Recall", "Precision", "F3", "Note"]
SCORE_ROW = [
    "20261119-003148-6c9e",
    "vc-codex-high-seeded-v2-healthcare-clinic-django",
    "20",
    "17/25 (68%)",
    "17/20 (85%)",
    "0.69",
    "",
]
SCORE_KEYS = ["Case", "Recall", "Precision", "F3"]


def test_a_console_too_narrow_for_the_key_columns_folds_them_and_cuts_no_score() -> None:
    console = recording(40)

    print_history(console, "Vulnerabilities", SCORE_HEADERS, [SCORE_ROW], SCORE_KEYS)

    text = console.export_text()
    first_part = text.split("Vulnerabilities (continued)", maxsplit=1)[0]
    assert "0.69" in first_part
    cells = [line.split("│")[2].strip() for line in first_part.splitlines() if "│" in line]
    assert "".join(cells) == SCORE_ROW[1]


def test_a_heading_is_not_wrapped_when_its_part_is_narrower_than_the_heading() -> None:
    console = recording(40)
    headers = ["Case", "Recall", "Precision", "F3", "N"]
    row = [SCORE_ROW[1], "17/25 (68%)", "17/20 (85%)", "0.69", "1"]

    print_history(console, "Vulnerabilities", headers, [row], SCORE_KEYS)

    lines = [line.strip() for line in console.export_text().splitlines()]
    assert lines.count("Vulnerabilities (continued)") == 1
