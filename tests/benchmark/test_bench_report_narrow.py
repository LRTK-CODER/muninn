import json
import re
import shutil
from collections import Counter
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from benchmark_support import (
    ONE_OF_THREE_PUBLIC,
    controlled,
    finding,
    record_controls_run,
    record_findings_run,
    record_run,
)
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app

runner = CliRunner()

AUTHENTICATION = ("20261114-153000-aaaa", "20261114-153100-bbbb")
VULNERABILITIES = ("20261114-153200-cccc", "20261114-153300-dddd")
AUTHORIZATION = ("20261114-153400-eeee", "20261114-153500-ffff")

CAUGHT = controlled("DELETE", "/products/:productId", ownership="missing")
BOTH_FOUND = controlled("POST", "/products", role="missing")

ROUTES = "shop/routes.js"


def report(columns: int) -> Result:
    return runner.invoke(app, ["bench", "report"], env={"COLUMNS": str(columns)})


@pytest.fixture
def scored(store: LocalRunStore, data_root: Path) -> None:
    first, second = AUTHENTICATION
    record_run(store, run_id=first, claims=ONE_OF_THREE_PUBLIC)
    record_run(store, run_id=second, minute=1)
    first, second = VULNERABILITIES
    record_findings_run(
        store, run_id=first, minute=2, findings=(finding(ROUTES, 13, cwe=306), finding(ROUTES, 5))
    )
    record_findings_run(
        store,
        run_id=second,
        minute=3,
        findings=(finding(ROUTES, 13, cwe=306), finding(ROUTES, 11, cwe=639)),
    )
    first, second = AUTHORIZATION
    record_controls_run(store, run_id=first, minute=4, endpoints=(CAUGHT,))
    record_controls_run(store, run_id=second, minute=5, endpoints=(CAUGHT, BOTH_FOUND))
    for run_id in (*AUTHENTICATION, *VULNERABILITIES, *AUTHORIZATION):
        result = runner.invoke(
            app, ["bench", "run", "--run", run_id, "--data-root", str(data_root)]
        )
        assert result.exit_code == 0, result.output


SAVED = {
    "Authentication": (AUTHENTICATION, ["1/3 (33%)", "3/3 (100%)", "3/3 (100%)", "1/1 (100%)"]),
    "Vulnerabilities": (VULNERABILITIES, ["1/2 (50%)", "2/2 (100%)", "2/2 (100%)", "1/1 (100%)"]),
    "Authorization": (AUTHORIZATION, ["1/2 (50%)", "2/2 (100%)", "2/2 (100%)", "1/1 (100%)"]),
}


def tables(output: str) -> dict[str, list[str]]:
    kinds: dict[str, list[str]] = {title: [] for title in SAVED}
    current = ""
    for line in output.splitlines():
        title = re.match(r"(Authentication|Vulnerabilities|Authorization)\b", line)
        if title:
            current = title.group(1)
        kinds[current].append(line)
    return kinds


@pytest.mark.usefixtures("scored")
@pytest.mark.parametrize("columns", [80, 100, 140])
@pytest.mark.parametrize("title", list(SAVED))
def test_every_saved_recall_and_precision_is_readable_in_a_narrow_terminal(
    title: str, columns: int
) -> None:
    result = report(columns)

    assert result.exit_code == 0, result.output
    assert "\u2026" not in result.output
    run_ids, values = SAVED[title]
    lines = tables(result.output)[title]
    text = "\n".join(lines)
    for run_id in run_ids:
        assert text.count(run_id) == 1
    for value, count in Counter(values).items():
        assert text.count(value) == count, (value, text)


@pytest.mark.usefixtures("scored")
def test_a_table_that_fits_the_terminal_is_printed_once() -> None:
    result = report(260)

    assert result.exit_code == 0, result.output
    assert "continued" not in result.output


@pytest.mark.usefixtures("scored")
def test_a_table_that_does_not_fit_continues_under_its_title() -> None:
    result = report(80)

    for title in SAVED:
        assert f"{title} (continued)" in result.output


ROWS = {
    "Authentication": [
        ("fakeshop", "1/3 (33%)", "1/1 (100%)"),
        ("fakeshop", "3/3 (100%)", "3/3 (100%)"),
    ],
    "Vulnerabilities": [
        ("fakeshop", "1/2 (50%)", "1/1 (100%)"),
        ("fakeshop", "2/2 (100%)", "2/2 (100%)"),
    ],
    "Authorization": [
        ("fakeshop", "1/2 (50%)", "1/1 (100%)"),
        ("fakeshop", "2/2 (100%)", "2/2 (100%)"),
    ],
}


def parts_of(output: str, title: str) -> list[str]:
    parts: list[list[str]] = []
    for line in output.splitlines():
        if re.fullmatch(rf"{title}( \(continued\))?\s*", line):
            parts.append([])
        if parts:
            parts[-1].append(line)
    return ["\n".join(part) for part in parts]


def cells_of(line: str) -> list[str]:
    return [cell.strip() for cell in line.split("\u2502")[1:-1]]


def row_cells(part: str, number: int) -> list[str]:
    for line in part.splitlines():
        cells = cells_of(line)
        if cells and cells[0] == str(number):
            return cells
    return []


@pytest.mark.usefixtures("scored")
@pytest.mark.parametrize("columns", [80, 100])
@pytest.mark.parametrize("title", list(SAVED))
def test_the_first_part_has_each_rows_case_recall_and_precision(title: str, columns: int) -> None:
    result = report(columns)

    assert result.exit_code == 0, result.output
    parts = parts_of(result.output, title)
    assert len(parts) > 1
    for number, (case, recall, precision) in enumerate(ROWS[title], 1):
        assert row_cells(parts[0], number)[1:4] == [case, recall, precision]


@pytest.mark.usefixtures("scored")
@pytest.mark.parametrize("title", list(SAVED))
def test_every_part_starts_with_the_row_number_column(title: str) -> None:
    result = report(80)

    parts = parts_of(result.output, title)
    assert len(parts) > 1
    for part in parts:
        header = next(line for line in part.splitlines() if "\u2503" in line)
        assert header.split("\u2503")[1].strip() == "#"
        assert [row_cells(part, number)[:1] for number in (1, 2)] == [["1"], ["2"]]


@pytest.mark.usefixtures("scored")
@pytest.mark.parametrize("title", list(SAVED))
def test_the_parts_after_the_first_do_not_repeat_the_run_column(title: str) -> None:
    result = report(80)

    parts = parts_of(result.output, title)
    headers = [part.splitlines()[2].split("\u2503")[1:-1] for part in parts]
    assert [header.strip() for part in headers for header in part].count("Run") == 1


LONG_CASE = "fakeshop-with-a-case-name-over-forty-characters-long"


@pytest.fixture
def long_named(store: LocalRunStore, tmp_path: Path, data_root: Path) -> Path:
    root = tmp_path / "long"
    shutil.copytree(data_root, root)
    for kind, field in (
        ("answers", "project"),
        ("authorization", "project"),
        ("vulnerabilities", "repo_id"),
    ):
        folder = root / "dev" / kind
        raw = json.loads((folder / "fakeshop.json").read_text())
        raw[field] = LONG_CASE
        (folder / f"{LONG_CASE}.json").write_text(json.dumps(raw))
        (folder / "fakeshop.json").unlink()
    shutil.copytree(root / "sources" / "fakeshop", root / "sources" / LONG_CASE)
    first, second, third = AUTHENTICATION[0], VULNERABILITIES[0], AUTHORIZATION[0]
    record_run(store, run_id=first, project=LONG_CASE, claims=ONE_OF_THREE_PUBLIC)
    record_findings_run(
        store,
        run_id=second,
        project=LONG_CASE,
        minute=2,
        findings=(finding(ROUTES, 13, cwe=306), finding(ROUTES, 5)),
    )
    record_controls_run(store, run_id=third, project=LONG_CASE, minute=4, endpoints=(CAUGHT,))
    for run_id in (first, second, third):
        result = runner.invoke(app, ["bench", "run", "--run", run_id, "--data-root", str(root)])
        assert result.exit_code == 0, result.output
    return root


@pytest.mark.usefixtures("long_named")
@pytest.mark.parametrize("title", list(SAVED))
def test_a_long_case_name_is_folded_and_its_scores_are_still_printed(title: str) -> None:
    result = report(80)

    assert "\u2026" not in result.output
    first = parts_of(result.output, title)[0]
    lines = [cells_of(line) for line in first.splitlines() if "\u2502" in line]
    assert lines[0][:1] == ["1"]
    assert "".join(cells[1] for cells in lines) == LONG_CASE
    assert lines[0][2:4] == list(ROWS[title][0][1:])
