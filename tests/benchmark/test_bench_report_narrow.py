import re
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
    parts = sum(line.startswith(title) for line in lines)
    for run_id in run_ids:
        assert text.count(run_id) == parts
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
