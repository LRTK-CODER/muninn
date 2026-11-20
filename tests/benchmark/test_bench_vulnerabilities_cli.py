import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from benchmark_support import (
    FAKESHOP_VULNERABILITIES,
    PERFECT,
    PINNED_HASH,
    entry,
    finding,
    make_repository,
    record_findings_run,
    record_run,
    result_of,
)
from benchmarks.scoring.history import ScoreHistory
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core.results import Finding

runner = CliRunner()

FIRST = "20261114-153000-aaaa"
SECOND = "20261114-153100-bbbb"
THIRD = "20261114-153200-cccc"
WIDE = {"COLUMNS": "260"}

ROUTES = "shop/routes.js"
MIXED: tuple[Finding, ...] = (
    finding(ROUTES, 13, cwe=306, kind="missing_authentication"),
    finding(ROUTES, 5, cwe=200, kind="information_exposure"),
    finding("shop/auth.js", 2, cwe=79, kind="xss"),
    finding(ROUTES, 15, cwe=89),
)


@pytest.fixture
def store(muninn_home: Path) -> LocalRunStore:
    return LocalRunStore(muninn_home)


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


def use_holdout(tmp_path: Path) -> Path:
    holdout = tmp_path / "data" / "holdout" / "vulnerabilities"
    holdout.mkdir(parents=True)
    shutil.copy(FAKESHOP_VULNERABILITIES, holdout / "fakeshop.json")
    return tmp_path / "data"


def write_cases(tmp_path: Path, cases: dict[str, tuple[str | None, list[dict[str, Any]]]]) -> Path:
    folder = tmp_path / "data" / "dev" / "vulnerabilities"
    folder.mkdir(parents=True)
    for name, (model, entries) in cases.items():
        raw = {
            "repo_id": name,
            "repo_url": None,
            "commit_sha": None,
            "authorship_model": model,
            "findings": entries,
        }
        (folder / f"{name}.json").write_text(json.dumps(raw))
    return tmp_path / "data"


def test_a_scan_run_is_scored_for_vulnerabilities_and_the_misses_are_listed(
    store: LocalRunStore, data_root: Path
) -> None:
    record_findings_run(store, run_id=FIRST, findings=MIXED)

    result = bench(data_root, "run")

    assert result.exit_code == 0, result.output
    for column in ("FP (trap/unlisted)", "Withheld", "Precision", "F3", "Cost"):
        assert column in result.output
    assert row(result.output, "fakeshop")[:11] == [
        "fakeshop",
        FIRST,
        "scan",
        "4",
        "1",
        "2 (1/1)",
        "1",
        "1",
        "1/2 (50%)",
        "1/3 (33%)",
        "0.48",
    ]
    assert "$1.00 (subscription, API list price)" in " ".join(result.output.split())
    assert "fakeshop: vulnerabilities not found" in result.output
    assert "  fakeshop-002  shop/routes.js:11  CWE-639  idor" in result.output
    assert "fakeshop: false positives" in result.output
    assert "  shop/routes.js:5  CWE-200  information_exposure  safe entry" in result.output
    assert "  shop/auth.js:2  CWE-79  xss  not in answers" in result.output
    assert "shop/routes.js:15" not in result.output
    assert "fakeshop-001" not in result.output


def test_a_perfect_scan_run_lists_nothing(store: LocalRunStore, data_root: Path) -> None:
    perfect = (
        finding(ROUTES, 13, cwe=306),
        finding(ROUTES, 11, cwe=639),
    )
    record_findings_run(store, run_id=FIRST, findings=perfect)

    result = bench(data_root, "run")

    assert result.exit_code == 0, result.output
    assert row(result.output, "fakeshop")[8:11] == ["2/2 (100%)", "2/2 (100%)", "1.00"]
    assert "vulnerabilities not found" not in result.output
    assert "false positives" not in result.output


def test_the_acceptable_location_of_an_answer_counts_through_the_cli(
    store: LocalRunStore, data_root: Path
) -> None:
    record_findings_run(store, run_id=FIRST, findings=(finding("shop/current.js", 11, cwe=285),))

    result = bench(data_root, "run")

    assert row(result.output, "fakeshop")[3:5] == ["1", "1"]


def test_both_tables_show_the_flow_of_the_run_they_scored(
    store: LocalRunStore, data_root: Path
) -> None:
    record_run(store, run_id=FIRST, flow_name="auth")
    record_findings_run(store, run_id=SECOND, minute=1, flow_name="scan")

    result = bench(data_root, "run")

    assert result.exit_code == 0, result.output
    authentication = section(result.output, "Authentication")
    vulnerabilities = section(result.output, "Vulnerabilities")
    assert row(authentication, "fakeshop")[1:3] == [FIRST, "auth"]
    assert row(vulnerabilities, "fakeshop")[1:3] == [SECOND, "scan"]


def test_a_scan_run_scores_for_authentication_too_when_it_has_that_result(
    store: LocalRunStore, data_root: Path
) -> None:
    record_findings_run(store, run_id=FIRST, flow_name="scan", findings=MIXED)
    store.write_node_result(FIRST, "auth", result_of(*PERFECT).to_json())

    result = bench(data_root, "run", "--run", FIRST)

    assert result.exit_code == 0, result.output
    authentication = section(result.output, "Authentication")
    vulnerabilities = section(result.output, "Vulnerabilities")
    assert row(authentication, "fakeshop")[1:3] == [FIRST, "scan"]
    assert row(vulnerabilities, "fakeshop")[1:3] == [FIRST, "scan"]


def test_the_totals_by_author_model_add_counts_before_taking_ratios(
    store: LocalRunStore, tmp_path: Path
) -> None:
    root = write_cases(
        tmp_path,
        {
            "alpha": ("GPT-5.5", [entry("a1")]),
            "beta": (None, [entry("b1"), entry("b2", start=60), entry("b3", start=100)]),
            "gamma": ("GPT-5.5", [entry("g1"), entry("g2", start=60)]),
        },
    )
    record_findings_run(store, run_id=FIRST, project="alpha", findings=(finding("app.py", 20),))
    record_findings_run(store, run_id=SECOND, project="beta", findings=())
    record_findings_run(
        store,
        run_id=THIRD,
        project="gamma",
        findings=(finding("app.py", 20), finding("x.py", 1), finding("y.py", 1)),
    )

    result = bench(root, "run")

    assert result.exit_code == 0, result.output
    totals = result.output.split("Vulnerabilities by app author model")[1]
    assert row(totals, "GPT-5.5") == [
        "GPT-5.5",
        "2",
        "4",
        "2",
        "2 (0/2)",
        "1",
        "0",
        "2/3 (67%)",
        "2/4 (50%)",
        "0.65",
    ]
    assert row(totals, "human") == [
        "human",
        "1",
        "0",
        "0",
        "0 (0/0)",
        "3",
        "0",
        "0/3 (0%)",
        "-",
        "0.00",
    ]
    assert row(totals, "all") == [
        "all",
        "3",
        "4",
        "2",
        "2 (0/2)",
        "4",
        "0",
        "2/6 (33%)",
        "2/4 (50%)",
        "0.34",
    ]


def test_the_holdout_set_shows_scores_but_not_what_was_missed(
    store: LocalRunStore, tmp_path: Path
) -> None:
    record_findings_run(store, run_id=FIRST, findings=MIXED)

    result = bench(use_holdout(tmp_path), "run", "--set", "holdout")

    assert result.exit_code == 0, result.output
    assert row(result.output, "fakeshop")[8:11] == ["1/2 (50%)", "1/3 (33%)", "0.48"]
    assert "not found" not in result.output
    assert "false positives" not in result.output
    assert "fakeshop-002" not in result.output
    assert "shop/routes.js" not in result.output


def test_nothing_to_score_in_either_kind_fails(store: LocalRunStore, data_root: Path) -> None:
    result = bench(data_root, "run")

    assert result.exit_code == 1
    assert "no run to score in the dev set" in result.output


def test_a_set_with_neither_kind_of_answer_fails_clearly(data_root: Path, tmp_path: Path) -> None:
    result = bench(tmp_path, "run", "--set", "holdout")

    assert result.exit_code == 1
    assert "no answers in" in result.output


def test_vulnerabilities_alone_are_enough_to_score(store: LocalRunStore, data_root: Path) -> None:
    record_findings_run(store, run_id=FIRST, findings=MIXED)

    result = bench(data_root, "run")

    assert result.exit_code == 0, result.output
    assert "Authentication" not in result.output
    assert "Vulnerability case" not in result.output
    assert "Case fakeshop: no run to score" in result.output


def test_authentication_alone_still_scores_and_says_nothing_has_findings(
    store: LocalRunStore, data_root: Path
) -> None:
    record_run(store, run_id=FIRST)

    result = bench(data_root, "run")

    assert result.exit_code == 0, result.output
    assert "Authentication" in result.output
    assert "Vulnerabilities" not in result.output
    assert "Vulnerability case fakeshop: no run to score" in result.output


def test_the_newest_run_with_findings_is_scored_even_when_a_newer_auth_run_exists(
    store: LocalRunStore, data_root: Path
) -> None:
    record_findings_run(store, run_id=FIRST, minute=0, findings=MIXED)
    record_run(store, run_id=SECOND, minute=1, flow_name="auth")

    result = bench(data_root, "run")

    assert result.exit_code == 0, result.output
    assert row(section(result.output, "Vulnerabilities"), "fakeshop")[1] == FIRST
    assert "Vulnerability case fakeshop: skipped. run " + SECOND in result.output


def test_a_run_a_person_joined_is_not_scored_for_vulnerabilities(
    store: LocalRunStore, data_root: Path
) -> None:
    record_findings_run(store, run_id=FIRST, minute=0, findings=MIXED)
    record_findings_run(store, run_id=SECOND, minute=1, human_message=True)

    result = bench(data_root, "run")

    assert row(section(result.output, "Vulnerabilities"), "fakeshop")[1] == FIRST
    assert f"run {SECOND} has a human message in list" in result.output


def test_a_named_run_that_cannot_be_scored_either_way_fails_with_the_reason(
    store: LocalRunStore, data_root: Path
) -> None:
    record_findings_run(store, run_id=FIRST, human_message=True)

    result = bench(data_root, "run", "--run", FIRST)

    assert result.exit_code == 1
    assert result.output.count("human message in list") == 1
    assert report().output.strip() == "No scores."


def test_a_named_run_with_no_findings_result_fails_when_no_auth_result_either(
    store: LocalRunStore, data_root: Path
) -> None:
    record_findings_run(store, run_id=FIRST, with_result=False)

    result = bench(data_root, "run", "--run", FIRST)

    assert result.exit_code == 1
    assert "no findings/1 result" in result.output
    assert "no endpoint-auth/1 result" in result.output


def test_a_run_of_a_project_with_only_a_vulnerability_case_is_scored_by_name(
    store: LocalRunStore, tmp_path: Path
) -> None:
    root = write_cases(tmp_path, {"solo": (None, [entry("s1")])})
    record_findings_run(store, run_id=FIRST, project="solo", findings=(finding("app.py", 20),))

    result = bench(root, "run", "--run", FIRST)

    assert result.exit_code == 0, result.output
    assert row(result.output, "solo")[1:5] == [FIRST, "scan", "1", "1"]


def test_a_run_of_another_project_names_the_cases_of_both_kinds(
    store: LocalRunStore, tmp_path: Path
) -> None:
    root = write_cases(tmp_path, {"solo": (None, [entry("s1")])})
    record_findings_run(store, run_id=FIRST, project="other")

    result = bench(root, "run", "--run", FIRST)

    assert result.exit_code == 1
    assert "no case for project 'other'" in result.output
    assert "cases: solo" in result.output


def test_the_source_of_a_vulnerability_run_is_not_compared_with_anything(
    store: LocalRunStore, data_root: Path
) -> None:
    record_findings_run(store, run_id=FIRST, source_snapshot="content-sha256:" + "0" * 64)

    result = bench(data_root, "run")

    assert result.exit_code == 0, result.output
    assert "Warning" not in result.output
    assert "differs" not in result.output
    assert "Source" not in result.output


def test_scoring_twice_keeps_one_vulnerability_row_with_counts_only(
    store: LocalRunStore, data_root: Path, muninn_home: Path
) -> None:
    record_findings_run(store, run_id=FIRST, findings=MIXED)

    bench(data_root, "run")
    bench(data_root, "run")

    with closing(sqlite3.connect(muninn_home / "muninn.db")) as conn:
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute("SELECT * FROM vulnerability_scores")]
    assert [r | {"scored_at": None} for r in rows] == [
        {
            "run_id": FIRST,
            "set_name": "dev",
            "case_id": "fakeshop",
            "scored_at": None,
            "findings": 4,
            "tp": 1,
            "fp_trap": 1,
            "fp_unlisted": 1,
            "fn": 1,
            "tn": 0,
            "withheld": 1,
        }
    ]


def test_report_shows_the_vulnerability_history_with_flow_change_and_cost(
    store: LocalRunStore, data_root: Path
) -> None:
    record_findings_run(store, run_id=FIRST, minute=0, findings=MIXED, note="baseline")
    record_findings_run(
        store,
        run_id=SECOND,
        minute=1,
        findings=(finding(ROUTES, 13, cwe=306), finding(ROUTES, 11, cwe=639)),
        note="second try",
    )
    bench(data_root, "run", "--run", FIRST)
    bench(data_root, "run", "--run", SECOND)

    result = report()

    assert result.exit_code == 0, result.output
    assert "Authentication" not in result.output
    first, second = [ln for ln in result.output.splitlines() if FIRST in ln or SECOND in ln]
    flat_first, flat_second = " ".join(first.split()), " ".join(second.split())
    assert f"│ {FIRST} │ scan │ dev │ fakeshop" in flat_first
    assert "1/2 (50%)" in flat_first
    assert "+50pp" not in flat_first
    assert "baseline" in flat_first
    assert "2/2 (100%)" in flat_second
    assert "+50pp" in flat_second
    assert "second try" in flat_second
    for flat in (flat_first, flat_second):
        assert "$1.00 (subscription, API list price)" in flat
        assert "4000/400" in flat
        assert "1m30s" in flat


def test_report_shows_both_kinds_with_their_flows(store: LocalRunStore, data_root: Path) -> None:
    record_run(store, run_id=FIRST, flow_name="auth")
    record_findings_run(store, run_id=SECOND, minute=1, findings=MIXED)
    bench(data_root, "run")

    result = report()

    authentication = section(result.output, "Authentication")
    vulnerabilities = section(result.output, "Vulnerabilities")
    assert row(authentication, FIRST)[:2] == [FIRST, "auth"]
    assert row(vulnerabilities, SECOND)[:2] == [SECOND, "scan"]


def test_report_filters_vulnerability_scores_by_set_and_case(
    store: LocalRunStore, data_root: Path
) -> None:
    record_findings_run(store, run_id=FIRST, findings=MIXED)
    bench(data_root, "run")

    assert FIRST in report("--set", "dev").output
    assert report("--set", "holdout").output.strip() == "No scores."
    assert FIRST in report("--case", "fakeshop").output
    assert report("--case", "other").output.strip() == "No scores."


def test_report_leaves_out_a_vulnerability_run_that_a_person_joined_later(
    store: LocalRunStore, data_root: Path
) -> None:
    record_findings_run(store, run_id=FIRST, minute=0, findings=MIXED)
    record_findings_run(store, run_id=SECOND, minute=1, findings=MIXED)
    bench(data_root, "run", "--run", FIRST)
    bench(data_root, "run", "--run", SECOND)
    store.append_message(SECOND, "vulnerabilities", {"role": "user", "content": "again"})

    result = report()

    assert FIRST in result.output
    assert f"Left out 1 run(s) with a human message: {SECOND}" in result.output
    assert SECOND not in result.output.split("Left out")[0]


def test_fetch_gets_the_source_of_a_vulnerability_only_case(
    tmp_path: Path, muninn_home: Path
) -> None:
    repository, commit = make_repository(tmp_path, ".")
    root = write_cases(tmp_path, {"solo": (None, [entry("s1")])})
    folder = root / "dev" / "vulnerabilities"
    raw = json.loads((folder / "solo.json").read_text())
    (folder / "solo.json").write_text(
        json.dumps({**raw, "repo_url": str(repository), "commit_sha": commit})
    )

    result = bench(root, "fetch")

    assert result.exit_code == 0, result.output
    assert f"solo: {muninn_home / 'benchmarks' / 'sources' / PINNED_HASH}" in result.output
    assert (muninn_home / "benchmarks" / "sources" / PINNED_HASH / "main.js").is_file()


def test_fetch_uses_the_auth_pin_when_a_case_has_both_kinds_of_answer(
    tmp_path: Path, muninn_home: Path, fakeshop_raw: dict[str, Any]
) -> None:
    repository, commit = make_repository(tmp_path, "services/shop")
    root = tmp_path / "data"
    (root / "dev" / "answers").mkdir(parents=True)
    (root / "dev" / "vulnerabilities").mkdir(parents=True)
    origin = {"repository": str(repository), "commit": commit, "path": "services/shop"}
    (root / "dev" / "answers" / "fakeshop.json").write_text(
        json.dumps({**fakeshop_raw, "origin": origin})
    )
    vulnerabilities = json.loads(FAKESHOP_VULNERABILITIES.read_text())
    vulnerabilities["repo_url"] = str(tmp_path / "does-not-exist")
    vulnerabilities["commit_sha"] = "a" * 40
    (root / "dev" / "vulnerabilities" / "fakeshop.json").write_text(json.dumps(vulnerabilities))

    result = bench(root, "fetch")

    assert result.exit_code == 0, result.output
    assert result.output.count("fakeshop:") == 1
    assert PINNED_HASH in result.output


def test_fetch_of_a_vulnerability_case_without_a_repository_says_so(tmp_path: Path) -> None:
    result = bench(use_holdout(tmp_path), "fetch", "--set", "holdout")

    assert result.exit_code == 1
    assert "case fakeshop has no repository and commit to fetch" in result.output


def test_a_label_scores_every_run_with_it_and_shows_mean_and_range(
    store: LocalRunStore, tmp_path: Path, muninn_home: Path
) -> None:
    root = write_cases(tmp_path, {"alpha": (None, [entry("a1")]), "beta": (None, [entry("b1")])})
    hit = (finding("app.py", 20),)
    for number, (project, findings) in enumerate(
        [("alpha", hit), ("beta", hit), ("alpha", ()), ("beta", hit)]
    ):
        record_findings_run(
            store,
            run_id=f"20261114-15300{number}-aaa{number}",
            project=project,
            minute=number,
            findings=findings,
            note="v1",
        )
    record_findings_run(
        store, run_id="20261114-153009-ffff", project="alpha", minute=9, findings=(), note="v2"
    )
    record_findings_run(store, run_id="20261114-153008-eeee", project="beta", minute=8, findings=())

    result = bench(root, "run", "--label", "v1")

    assert result.exit_code == 0, result.output
    table = section(result.output, "Vulnerabilities over repeated runs, mean (min..max)")
    assert row(table, "alpha") == [
        "alpha",
        "2",
        "50% (0%..100%)",
        "100% (100%..100%)",
        "0.50 (0.00..1.00)",
        "$1.00 (1.00..1.00)",
    ]
    assert row(table, "beta") == [
        "beta",
        "2",
        "100% (100%..100%)",
        "100% (100%..100%)",
        "1.00 (1.00..1.00)",
        "$1.00 (1.00..1.00)",
    ]
    assert row(table, "all, per pass") == [
        "all, per pass",
        "2",
        "75% (50%..100%)",
        "100% (100%..100%)",
        "0.76 (0.53..1.00)",
        "",
    ]
    assert "20261114-153009-ffff" not in result.output
    assert "20261114-153008-eeee" not in result.output
    assert len(ScoreHistory(muninn_home).list_vulnerability_scores()) == 4


def test_a_label_with_no_runs_fails_and_cannot_be_combined_with_run(
    store: LocalRunStore, data_root: Path
) -> None:
    record_findings_run(store, run_id=FIRST, note="v1")

    missing = bench(data_root, "run", "--label", "nope")
    both = bench(data_root, "run", "--label", "v1", "--run", FIRST)

    assert missing.exit_code == 1
    assert "no run labeled 'nope' to score in the dev set" in missing.output
    assert both.exit_code == 1
    assert "--run and --label cannot be used together" in both.output


def test_a_label_with_a_case_left_unscanned_shows_no_set_total(
    store: LocalRunStore, tmp_path: Path
) -> None:
    root = write_cases(tmp_path, {"alpha": (None, [entry("a1")]), "beta": (None, [entry("b1")])})
    record_findings_run(
        store,
        run_id="20261114-153000-aaa0",
        project="alpha",
        minute=0,
        findings=(finding("app.py", 20),),
        note="v1",
    )

    result = bench(root, "run", "--label", "v1")

    assert result.exit_code == 0, result.output
    table = section(result.output, "Vulnerabilities over repeated runs, mean (min..max)")
    assert row(table, "all, per pass")[1:5] == ["0", "-", "-", "-"]
    assert "No complete pass: no scored run for beta" in result.output


LISTS_TITLE = "Vulnerabilities by list, all runs added"


def hardening_cases(tmp_path: Path) -> Path:
    return write_cases(
        tmp_path,
        {"alpha": (None, [entry("a1"), entry("a2", start=60, cwes=("CWE-614",))])},
    )


def test_the_lists_are_scored_apart_under_the_score_that_is_printed_today(
    store: LocalRunStore, tmp_path: Path
) -> None:
    record_findings_run(
        store,
        run_id=FIRST,
        project="alpha",
        findings=(
            finding("app.py", 20),
            finding("app.py", 60, cwe=614),
            finding("app.py", 300, cwe=614),
        ),
    )

    result = bench(hardening_cases(tmp_path), "run")

    assert result.exit_code == 0, result.output
    assert row(section(result.output, "Vulnerabilities"), "alpha")[3:11] == [
        "3",
        "2",
        "1 (0/1)",
        "0",
        "0",
        "2/2 (100%)",
        "2/3 (67%)",
        "0.95",
    ]
    assert result.output.index("Vulnerabilities by app author model") < result.output.index(
        LISTS_TITLE
    )
    table = section(result.output, LISTS_TITLE)
    assert row(table, "Findings list")[1:] == [
        "1",
        "1",
        "1",
        "0 (0/0)",
        "0",
        "100.0%",
        "100.0%",
        "1.000",
    ]
    assert row(table, "Hardening list")[1:] == [
        "1",
        "2",
        "1",
        "1 (0/1)",
        "0",
        "100.0%",
        "50.0%",
        "0.909",
    ]


def test_a_list_with_nothing_to_score_shows_dashes(store: LocalRunStore, tmp_path: Path) -> None:
    root = write_cases(tmp_path, {"alpha": (None, [entry("a1")])})
    record_findings_run(store, run_id=FIRST, project="alpha", findings=(finding("app.py", 20),))

    result = bench(root, "run")

    assert row(section(result.output, LISTS_TITLE), "Hardening list")[1:] == [
        "1",
        "0",
        "0",
        "0 (0/0)",
        "0",
        "-",
        "-",
        "-",
    ]


def test_the_lists_of_a_label_add_the_counts_of_all_its_runs(
    store: LocalRunStore, tmp_path: Path, muninn_home: Path
) -> None:
    root = hardening_cases(tmp_path)
    both = (finding("app.py", 20), finding("app.py", 60, cwe=614))
    for number, findings in enumerate([both, both[:1]]):
        record_findings_run(
            store,
            run_id=f"20261114-15300{number}-aaa{number}",
            project="alpha",
            minute=number,
            findings=findings,
            note="v1",
        )

    result = bench(root, "run", "--label", "v1")

    assert result.exit_code == 0, result.output
    table = section(result.output, LISTS_TITLE)
    assert row(table, "Findings list")[1:] == [
        "2",
        "2",
        "2",
        "0 (0/0)",
        "0",
        "100.0%",
        "100.0%",
        "1.000",
    ]
    assert row(table, "Hardening list")[1:] == [
        "2",
        "1",
        "1",
        "0 (0/0)",
        "1",
        "50.0%",
        "100.0%",
        "0.526",
    ]
    assert len(ScoreHistory(muninn_home).list_vulnerability_scores()) == 2


def test_the_holdout_set_shows_the_lists_as_scores_only(
    store: LocalRunStore, tmp_path: Path
) -> None:
    record_findings_run(store, run_id=FIRST, findings=MIXED)

    result = bench(use_holdout(tmp_path), "run", "--set", "holdout")

    assert row(section(result.output, LISTS_TITLE), "Findings list")[1:4] == ["1", "4", "1"]
    assert "shop/routes.js" not in result.output
