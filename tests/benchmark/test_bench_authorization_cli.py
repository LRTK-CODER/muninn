import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from benchmark_support import (
    FAKESHOP_AUTHORIZATION,
    controlled,
    record_controls_run,
    record_run,
)
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core.results import ControlledEndpoint

runner = CliRunner()

FIRST = "20261114-153000-aaaa"
SECOND = "20261114-153100-bbbb"
WIDE = {"COLUMNS": "260"}

CAUGHT = controlled("DELETE", "/products/:productId", ownership="missing")
MISSED = controlled("POST", "/products", role="present")
FALSE_ALARM = controlled("GET", "/admin/stats", role="missing")
OUTSIDE = controlled("PUT", "/products/:productId", ownership="missing")
BOTH_FOUND = controlled("POST", "/products", role="missing")
KEPT = controlled("GET", "/products/:productId", ownership="present")

TABLE: tuple[ControlledEndpoint, ...] = (CAUGHT, MISSED, FALSE_ALARM, OUTSIDE, KEPT)


def bench(data_root: Path, *arguments: str) -> Result:
    return runner.invoke(app, ["bench", *arguments, "--data-root", str(data_root)], env=WIDE)


def report(*arguments: str) -> Result:
    return runner.invoke(app, ["bench", "report", *arguments], env=WIDE)


def section(output: str, title: str) -> str:
    lines = output.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == title)
    end = next(i for i in range(start, len(lines)) if lines[i].startswith("└"))
    return "\n".join(lines[start : end + 1])


def row(output: str, label: str) -> list[str]:
    [line] = [
        ln for ln in output.splitlines() if ln.startswith("│") and ln.lstrip("│ ").startswith(label)
    ]
    return [cell.strip() for cell in line.strip().strip("│").split("│")]


def only_authorization(tmp_path: Path, answer_set: str) -> Path:
    folder = tmp_path / "data" / answer_set / "authorization"
    folder.mkdir(parents=True)
    shutil.copy(FAKESHOP_AUTHORIZATION, folder / "fakeshop.json")
    return tmp_path / "data"


@pytest.fixture
def store(muninn_home: Path) -> LocalRunStore:
    return LocalRunStore(muninn_home)


def test_the_authorization_table_counts_what_the_controls_table_claims(
    store: LocalRunStore, data_root: Path
) -> None:
    record_controls_run(store, run_id=FIRST, endpoints=TABLE)

    result = bench(data_root, "run")

    assert result.exit_code == 0, result.output
    table = section(result.output, "Authorization")
    assert row(table, "fakeshop") == [
        "fakeshop",
        FIRST,
        "authorize",
        "1/2 (50%)",
        "1/2 (50%)",
        "1",
        "1",
        "1",
        "0",
        "1",
        "ok",
    ]
    assert row(table, "all")[3:-1] == row(table, "fakeshop")[3:-1]


def test_the_dev_set_lists_the_missed_endpoint_and_the_false_alarm(
    store: LocalRunStore, data_root: Path
) -> None:
    record_controls_run(store, run_id=FIRST, endpoints=TABLE)

    result = bench(data_root, "run")

    assert "fakeshop: authorization missed\n  POST /products\n" in result.output
    assert "fakeshop: authorization false alarms\n  GET /admin/stats\n" in result.output
    assert "/products/{}" not in result.output.split("authorization missed")[1]


def test_an_answer_endpoint_missing_from_the_controls_table_is_counted_and_marked(
    store: LocalRunStore, data_root: Path
) -> None:
    record_controls_run(store, run_id=FIRST, endpoints=(CAUGHT, KEPT))

    result = bench(data_root, "run")

    assert row(section(result.output, "Authorization"), "fakeshop")[3:] == [
        "1/2 (50%)",
        "1/1 (100%)",
        "1",
        "1",
        "0",
        "2",
        "0",
        "ok",
    ]
    assert "  POST /products  (not in the controls table)" in result.output


def test_the_holdout_set_shows_the_counts_but_no_endpoint(
    store: LocalRunStore, tmp_path: Path
) -> None:
    record_controls_run(store, run_id=FIRST, endpoints=TABLE)

    result = bench(only_authorization(tmp_path, "holdout"), "run", "--set", "holdout")

    assert result.exit_code == 0, result.output
    assert row(section(result.output, "Authorization"), "fakeshop")[3:6] == [
        "1/2 (50%)",
        "1/2 (50%)",
        "1",
    ]
    assert "missed" not in result.output
    assert "false alarms" not in result.output
    for name in ("/products", "/admin/stats", "DELETE", "POST"):
        assert name not in result.output


def test_a_run_without_a_controls_table_is_not_scored_and_not_counted_as_zero(
    store: LocalRunStore, data_root: Path, muninn_home: Path
) -> None:
    record_controls_run(store, run_id=FIRST, with_result=False)
    record_run(store, run_id=SECOND, minute=1, flow_name="auth")

    result = bench(data_root, "run")

    assert result.exit_code == 0, result.output
    assert "Authorization" not in result.output.replace("Authorization case", "")
    assert f"Authorization case fakeshop: skipped. run {SECOND} has no endpoint-controls/1" in (
        result.output
    )
    assert "Authorization case fakeshop: no run to score (project 'fakeshop')." in result.output
    with closing(sqlite3.connect(muninn_home / "muninn.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM authorization_scores").fetchone() == (0,)


def test_nothing_to_score_in_authorization_alone_fails(
    store: LocalRunStore, tmp_path: Path
) -> None:
    result = bench(only_authorization(tmp_path, "dev"), "run")

    assert result.exit_code == 1
    assert "no run to score in the dev set" in result.output


def test_a_set_whose_only_answers_are_authorization_answers_is_not_empty(
    store: LocalRunStore, tmp_path: Path
) -> None:
    record_controls_run(store, run_id=FIRST, endpoints=TABLE)

    result = bench(only_authorization(tmp_path, "dev"), "run")

    assert result.exit_code == 0, result.output
    assert "no answers" not in result.output


def test_a_run_a_person_joined_is_not_scored_for_authorization(
    store: LocalRunStore, data_root: Path
) -> None:
    record_controls_run(store, run_id=FIRST, endpoints=TABLE)
    record_controls_run(store, run_id=SECOND, minute=1, endpoints=(), human_message=True)

    result = bench(data_root, "run")

    assert row(section(result.output, "Authorization"), "fakeshop")[1] == FIRST
    assert f"run {SECOND} has a human message in list" in result.output


def test_a_named_run_is_scored_for_authorization(store: LocalRunStore, data_root: Path) -> None:
    record_controls_run(store, run_id=FIRST, endpoints=TABLE)
    record_controls_run(store, run_id=SECOND, minute=1, endpoints=(CAUGHT, MISSED))

    result = bench(data_root, "run", "--run", FIRST)

    assert result.exit_code == 0, result.output
    assert row(section(result.output, "Authorization"), "fakeshop")[1] == FIRST


def test_scoring_twice_keeps_one_authorization_row_with_counts_only(
    store: LocalRunStore, data_root: Path, muninn_home: Path
) -> None:
    record_controls_run(store, run_id=FIRST, endpoints=TABLE)

    bench(data_root, "run")
    bench(data_root, "run")

    with closing(sqlite3.connect(muninn_home / "muninn.db")) as conn:
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute("SELECT * FROM authorization_scores")]
    assert [r | {"scored_at": None} for r in rows] == [
        {
            "run_id": FIRST,
            "set_name": "dev",
            "case_id": "fakeshop",
            "scored_at": None,
            "snapshot_matches": 1,
            "caught": 1,
            "missed": 1,
            "false_alarms": 1,
            "protected_kept": 1,
            "not_listed": 0,
            "outside": 1,
        }
    ]


def test_report_shows_the_authorization_history_with_the_change_in_recall(
    store: LocalRunStore, data_root: Path
) -> None:
    record_controls_run(store, run_id=FIRST, endpoints=(CAUGHT,), note="baseline")
    record_controls_run(
        store, run_id=SECOND, minute=1, endpoints=(CAUGHT, BOTH_FOUND), note="better"
    )
    bench(data_root, "run", "--run", FIRST)
    bench(data_root, "run", "--run", SECOND)

    result = report()

    assert result.exit_code == 0, result.output
    first, second = [ln for ln in result.output.splitlines() if FIRST in ln or SECOND in ln]
    flat_first, flat_second = " ".join(first.split()), " ".join(second.split())
    assert f"│ {FIRST} │ authorize │ dev │ fakeshop" in flat_first
    assert "1/2 (50%)" in flat_first
    assert "baseline" in flat_first
    assert "2/2 (100%)" in flat_second
    assert "+50pp" in flat_second
    assert "$1.00 (subscription, API list price)" in flat_second
    assert "1m30s" in flat_second


def test_report_filters_authorization_scores_by_set_and_case(
    store: LocalRunStore, data_root: Path
) -> None:
    record_controls_run(store, run_id=FIRST, endpoints=TABLE)
    bench(data_root, "run")

    assert FIRST in report("--set", "dev").output
    assert report("--set", "holdout").output.strip() == "No scores."
    assert FIRST in report("--case", "fakeshop").output
    assert report("--case", "other").output.strip() == "No scores."


def test_report_leaves_out_an_authorization_run_that_a_person_joined_later(
    store: LocalRunStore, data_root: Path
) -> None:
    record_controls_run(store, run_id=FIRST, endpoints=TABLE)
    bench(data_root, "run")
    store.append_message(FIRST, "list", {"role": "user", "content": "look at the admin routes"})

    result = report()

    assert "No scores." in result.output
    assert f"Left out 1 run(s) with a human message: {FIRST}" in result.output


OTHER_SOURCE = "content-sha256:" + "0" * 64


def test_a_run_of_another_source_is_scored_for_authorization_with_a_warning(
    store: LocalRunStore, data_root: Path
) -> None:
    record_controls_run(store, run_id=FIRST, endpoints=TABLE, source_snapshot=OTHER_SOURCE)

    result = bench(data_root, "run")

    assert result.exit_code == 0, result.output
    assert row(section(result.output, "Authorization"), "fakeshop")[-1] == "differs"
    assert (
        f"Warning: run {FIRST} was made from a source that is not the one "
        "the fakeshop authorization answers pin."
    ) in result.output


def test_a_run_of_the_pinned_source_is_marked_ok_for_authorization(
    store: LocalRunStore, data_root: Path
) -> None:
    record_controls_run(store, run_id=FIRST, endpoints=TABLE)

    result = bench(data_root, "run")

    assert row(section(result.output, "Authorization"), "fakeshop")[-1] == "ok"
    assert "Warning" not in result.output


def test_report_marks_an_authorization_score_of_another_source(
    store: LocalRunStore, data_root: Path
) -> None:
    record_controls_run(store, run_id=FIRST, endpoints=TABLE, source_snapshot=OTHER_SOURCE)
    record_controls_run(store, run_id=SECOND, minute=1, endpoints=TABLE)
    bench(data_root, "run", "--run", FIRST)
    bench(data_root, "run", "--run", SECOND)

    result = report()

    first, second = [ln for ln in result.output.splitlines() if FIRST in ln or SECOND in ln]
    assert "differs" in first
    assert "ok" in second
