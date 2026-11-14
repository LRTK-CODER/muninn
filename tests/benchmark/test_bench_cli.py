import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from benchmark_support import (
    FAKESHOP_ANSWERS,
    ONE_OF_THREE_PUBLIC,
    PINNED_HASH,
    make_repository,
    record_run,
)
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app

runner = CliRunner()

FIRST = "20261114-153000-aaaa"
SECOND = "20261114-153100-bbbb"
THIRD = "20261114-153200-cccc"
WIDE = {"COLUMNS": "220"}


@pytest.fixture
def store(muninn_home: Path) -> LocalRunStore:
    return LocalRunStore(muninn_home)


def bench(data_root: Path, *arguments: str) -> Result:
    return runner.invoke(app, ["bench", *arguments, "--data-root", str(data_root)], env=WIDE)


def report(*arguments: str) -> Result:
    return runner.invoke(app, ["bench", "report", *arguments], env=WIDE)


def test_bench_is_part_of_the_muninn_command() -> None:
    result = runner.invoke(app, ["bench"])

    assert result.exit_code == 2
    for command in ("run", "report", "fetch"):
        assert command in result.output


def test_run_scores_the_latest_run_of_each_case_and_lists_what_was_missed(
    store: LocalRunStore, data_root: Path
) -> None:
    record_run(store, run_id=SECOND, claims=ONE_OF_THREE_PUBLIC)

    result = bench(data_root, "run")

    assert result.exit_code == 0, result.output
    assert "fakeshop" in result.output
    assert SECOND in result.output
    assert "1/3 (33%)" in result.output
    assert "fakeshop: not matched" in result.output
    assert "GET /products: answer public, muninn authenticated" in result.output
    assert "GET /products/{}: answer public, muninn authenticated" in result.output
    assert "Warning" not in result.output


def test_a_perfect_run_scores_everything_and_lists_nothing(
    store: LocalRunStore, data_root: Path
) -> None:
    record_run(store, run_id=FIRST)

    result = bench(data_root, "run")

    assert result.exit_code == 0, result.output
    assert result.output.count("3/3 (100%)") == 2
    assert "not matched" not in result.output


def test_run_scores_one_named_run_even_when_a_newer_one_exists(
    store: LocalRunStore, data_root: Path
) -> None:
    record_run(store, run_id=FIRST, minute=0, claims=ONE_OF_THREE_PUBLIC)
    record_run(store, run_id=SECOND, minute=1)

    result = bench(data_root, "run", "--run", FIRST)

    assert result.exit_code == 0, result.output
    assert FIRST in result.output
    assert "1/3 (33%)" in result.output


def test_a_run_with_a_human_message_is_refused_when_named(
    store: LocalRunStore, data_root: Path
) -> None:
    record_run(store, run_id=FIRST, human_message=True)

    result = bench(data_root, "run", "--run", FIRST)

    assert result.exit_code == 1
    assert "human message in list" in result.output
    assert report().output.strip() == "No scores."


def test_the_latest_run_is_skipped_when_a_person_took_part_and_the_one_before_is_scored(
    store: LocalRunStore, data_root: Path
) -> None:
    record_run(store, run_id=FIRST, minute=0)
    record_run(store, run_id=SECOND, minute=1, human_message=True)

    result = bench(data_root, "run")

    assert result.exit_code == 0, result.output
    assert FIRST in result.output
    assert "skipped" in result.output
    assert SECOND in result.output.split("skipped")[1]


def test_a_run_of_a_project_with_no_case_is_refused(store: LocalRunStore, data_root: Path) -> None:
    record_run(store, run_id=FIRST, project="other")

    result = bench(data_root, "run", "--run", FIRST)

    assert result.exit_code == 1
    assert "no case for project 'other'" in result.output


def test_nothing_to_score_fails(store: LocalRunStore, data_root: Path) -> None:
    result = bench(data_root, "run")

    assert result.exit_code == 1
    assert "no run to score" in result.output


def test_an_unknown_run_or_a_set_without_answers_fails_clearly(
    store: LocalRunStore, data_root: Path
) -> None:
    missing = bench(data_root, "run", "--run", FIRST)
    empty = bench(data_root, "run", "--set", "holdout")

    assert missing.exit_code == 1
    assert "does not exist" in missing.output
    assert empty.exit_code == 1
    assert "no answers in" in empty.output


def test_a_run_of_another_source_is_scored_with_a_warning(
    store: LocalRunStore, data_root: Path
) -> None:
    record_run(store, run_id=FIRST, source_snapshot="content-sha256:" + "0" * 64)

    result = bench(data_root, "run")

    assert result.exit_code == 0, result.output
    assert "differs" in result.output
    assert f"Warning: run {FIRST} was made from a source that is not the one" in result.output


def test_the_holdout_set_shows_scores_but_not_what_was_missed(
    store: LocalRunStore, tmp_path: Path
) -> None:
    holdout = tmp_path / "data" / "holdout" / "answers"
    holdout.mkdir(parents=True)
    shutil.copy(FAKESHOP_ANSWERS, holdout / "fakeshop.json")
    record_run(store, run_id=FIRST, claims=ONE_OF_THREE_PUBLIC)

    result = bench(tmp_path / "data", "run", "--set", "holdout")

    assert result.exit_code == 0, result.output
    assert "1/3 (33%)" in result.output
    assert "not matched" not in result.output
    assert "/products" not in result.output


def test_scoring_a_run_twice_keeps_one_row(
    store: LocalRunStore, data_root: Path, muninn_home: Path
) -> None:
    record_run(store, run_id=FIRST)

    bench(data_root, "run")
    bench(data_root, "run")

    with closing(sqlite3.connect(muninn_home / "muninn.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM bench_scores").fetchone() == (1,)


def test_the_stored_row_holds_counts_not_endpoint_labels(
    store: LocalRunStore, data_root: Path, muninn_home: Path
) -> None:
    record_run(store, run_id=FIRST, claims=ONE_OF_THREE_PUBLIC)
    bench(data_root, "run")

    with closing(sqlite3.connect(muninn_home / "muninn.db")) as conn:
        conn.row_factory = sqlite3.Row
        row = dict(conn.execute("SELECT * FROM bench_scores").fetchone())

    assert row | {"scored_at": None} == {
        "run_id": FIRST,
        "set_name": "dev",
        "case_id": "fakeshop",
        "scored_at": None,
        "snapshot_matches": 1,
        "answers": 6,
        "correct": 4,
        "unknown": 0,
        "false_public": 0,
        "false_authenticated": 2,
        "missing": 0,
        "extra": 0,
        "public_total": 3,
        "public_caught": 1,
    }


def test_report_without_scores_says_so() -> None:
    result = report()

    assert result.exit_code == 0
    assert "No scores." in result.output


def test_report_lists_scores_with_change_cost_tokens_and_time(
    store: LocalRunStore, data_root: Path
) -> None:
    record_run(store, run_id=FIRST, minute=0, claims=ONE_OF_THREE_PUBLIC, note="baseline")
    record_run(store, run_id=SECOND, minute=1, note="check decorators")
    bench(data_root, "run", "--run", FIRST)
    bench(data_root, "run", "--run", SECOND)

    result = report()

    assert result.exit_code == 0, result.output
    lines = [line for line in result.output.splitlines() if FIRST in line or SECOND in line]
    first, second = lines
    assert "1/3 (33%)" in first
    assert "baseline" in first
    assert "+67pp" not in first
    assert "3/3 (100%)" in second
    assert "+67pp" in second
    assert "check decorators" in second
    for line in lines:
        assert "$0.75 (subscription, API list price)" in " ".join(line.split())
        assert "3000/300" in line
        assert "1m30s" in line
        assert "ok" in line


def test_report_shows_unknown_cost_when_any_node_could_not_be_priced(
    store: LocalRunStore, data_root: Path
) -> None:
    record_run(store, run_id=FIRST, cost=None)
    bench(data_root, "run")

    [line] = [line for line in report().output.splitlines() if FIRST in line]

    assert "unknown" in line
    assert "$" not in line


def test_report_filters_by_set_and_case(store: LocalRunStore, data_root: Path) -> None:
    record_run(store, run_id=FIRST)
    bench(data_root, "run")

    assert FIRST in report("--set", "dev").output
    assert report("--set", "holdout").output.strip() == "No scores."
    assert FIRST in report("--case", "fakeshop").output
    assert report("--case", "other").output.strip() == "No scores."


def test_report_leaves_out_a_scored_run_that_a_person_joined_later(
    store: LocalRunStore, data_root: Path
) -> None:
    record_run(store, run_id=FIRST, minute=0)
    record_run(store, run_id=SECOND, minute=1)
    bench(data_root, "run", "--run", FIRST)
    bench(data_root, "run", "--run", SECOND)
    store.append_message(SECOND, "auth", {"role": "user", "content": "look again"})

    result = report()

    assert FIRST in result.output
    assert f"Left out 1 run(s) with a human message: {SECOND}" in result.output
    assert SECOND not in result.output.split("Left out")[0]


def test_fetch_keeps_the_verified_source_under_its_hash(
    tmp_path: Path, muninn_home: Path, fakeshop_raw: dict[str, Any]
) -> None:
    repository, commit = make_repository(tmp_path, "services/shop")
    answers = tmp_path / "data" / "dev" / "answers"
    answers.mkdir(parents=True)
    origin = {"repository": str(repository), "commit": commit, "path": "services/shop"}
    (answers / "fakeshop.json").write_text(json.dumps({**fakeshop_raw, "origin": origin}))

    result = bench(tmp_path / "data", "fetch", "fakeshop")

    kept = muninn_home / "benchmarks" / "sources" / PINNED_HASH
    assert result.exit_code == 0, result.output
    assert PINNED_HASH in result.output
    assert (kept / "main.js").is_file()


def test_fetch_names_a_case_that_does_not_exist(data_root: Path) -> None:
    result = bench(data_root, "fetch", "nope")

    assert result.exit_code == 1
    assert "no such case in the dev set: nope" in result.output
