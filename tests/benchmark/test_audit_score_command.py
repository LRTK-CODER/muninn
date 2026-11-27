import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from benchmark_support import (
    entry,
    record_findings_run,
    record_run,
    vulnerability_case,
)
from benchmarks.audit.score import main
from muninn.adapters.run_store import LocalRunStore
from muninn.core.models import Billing, NodeRun, NodeStatus, RunStatus
from muninn.core.results import Finding

CASE = "fakeshop"
SECRET_FILE = "src/secret_routes.py"
SECRET_IDS = ("ANSWER-7f3c", "ANSWER-9a1d", "TRAP-2b8e", "HELD-5d40")
SECRET_CLASS = "zebra_class"
AUDIT_RUN = "20261127-001039-a825"
FINDINGS_RUN = "20261127-003735-9f59"


@pytest.fixture
def store(muninn_home: Path) -> LocalRunStore:
    return LocalRunStore(muninn_home)


@pytest.fixture
def benchmarks(tmp_path: Path) -> Path:
    root = tmp_path / "benchmarks"
    folder = root / "dev" / "vulnerabilities"
    folder.mkdir(parents=True)
    answers = vulnerability_case(
        entry(SECRET_IDS[0], SECRET_FILE, 20, cwes=("CWE-89",), vulnerability_class=SECRET_CLASS),
        entry(SECRET_IDS[1], SECRET_FILE, 90, cwes=("CWE-798",), vulnerability_class=SECRET_CLASS),
        entry(SECRET_IDS[2], SECRET_FILE, 200, vulnerable=False, vulnerability_class=SECRET_CLASS),
        entry(SECRET_IDS[3], SECRET_FILE, 300, scoring="non_scoring"),
        case_id=CASE,
    ).answers
    (folder / f"{CASE}.json").write_text(answers.model_dump_json(), encoding="utf-8")
    return root


def record(verdict: str, *places: int) -> dict[str, Any]:
    entries = [{"file": SECRET_FILE, "line": line} for line in places]
    return {
        "verdict": verdict,
        "fingerprint": f"fp-{verdict}-{places}",
        "trace": [{**entries[0], "kind": "sink", "scope": "x", "description": "d"}],
        "evidence": [{**place, "description": "d"} for place in entries[1:]],
    }


RECORDS = [
    record("needs_validation", 22),
    record("confirmed", 200, 90),
    record("needs_validation", 300),
    record("needs_validation", 500),
    record("rejected", 20),
]


def record_audit_run(
    store: LocalRunStore,
    tmp_path: Path,
    run_id: str,
    records: list[dict[str, Any]] | None,
    *,
    project: str = CASE,
    status: RunStatus = RunStatus.SUCCEEDED,
) -> None:
    record_run(
        store, run_id=run_id, project=project, with_result=False, status=status, flow_name="audit"
    )
    store.save_node_run(
        NodeRun(
            run_id=run_id,
            node_id="audit",
            position=3,
            kind="audit",
            status=NodeStatus.SUCCEEDED,
            billing=Billing.SUBSCRIPTION,
        )
    )
    if records is not None:
        source = tmp_path / f"output-{run_id}"
        source.mkdir()
        (source / "findings.json").write_text(json.dumps(records), encoding="utf-8")
        store.copy_node_output(source, run_id, "audit")


def located(file: str, line: int, *evidence: int) -> Finding:
    return Finding.model_validate(
        {
            "title": "A finding",
            "kind": "sql_injection",
            "cwe": 89,
            "location": {"file": file, "line": line},
            "endpoint": None,
            "reason": "test",
            "evidence": [{"file": file, "line": e} for e in evidence],
        }
    )


def score(
    capsys: pytest.CaptureFixture[str], benchmarks: Path, *arguments: str
) -> tuple[int, str, str]:
    code = main(list(arguments), benchmarks=benchmarks)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def words(line: str) -> list[str]:
    return line.replace("|", " ").split()


def test_an_audit_run_prints_its_line_and_the_total(
    store: LocalRunStore, tmp_path: Path, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path, AUDIT_RUN, RECORDS)

    code, out, err = score(capsys, benchmarks, AUDIT_RUN)

    assert code == 0, err
    run_line, total_line = out.splitlines()
    expected = [
        "items",
        "4",
        "right",
        "2",
        "wrong",
        "1",
        "withheld",
        "1",
        "answers",
        "found",
        "2/2",
        "recall",
        "100.0%",
        "precision",
        "66.7%",
        "F3",
        "0.952",
        "recall",
        "findings-kind",
        "100.0%",
        "hardening-kind",
        "100.0%",
    ]
    assert words(run_line) == [AUDIT_RUN, *expected]
    assert words(total_line) == ["total", *expected]
    assert err == ""


def test_a_findings_run_is_read_by_its_location_and_its_evidence(
    store: LocalRunStore, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_findings_run(
        store,
        run_id=FINDINGS_RUN,
        project=CASE,
        findings=(
            located(SECRET_FILE, 500, 20),
            located(SECRET_FILE, 200),
            located(SECRET_FILE, 700),
        ),
    )

    code, out, err = score(capsys, benchmarks, FINDINGS_RUN)

    assert code == 0, err
    assert words(out.splitlines()[0]) == [
        FINDINGS_RUN,
        *[
            "items",
            "3",
            "right",
            "1",
            "wrong",
            "2",
            "withheld",
            "0",
            "answers",
            "found",
            "1/2",
            "recall",
            "50.0%",
            "precision",
            "33.3%",
            "F3",
            "0.476",
            "recall",
            "findings-kind",
            "100.0%",
            "hardening-kind",
            "0.0%",
        ],
    ]


def test_the_total_adds_the_counts_of_the_runs(
    store: LocalRunStore, tmp_path: Path, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path, AUDIT_RUN, RECORDS)
    record_findings_run(
        store, run_id=FINDINGS_RUN, project=CASE, findings=(located(SECRET_FILE, 22),), minute=1
    )

    code, out, err = score(capsys, benchmarks, AUDIT_RUN, FINDINGS_RUN)

    assert code == 0, err
    lines = [words(line) for line in out.splitlines()]
    assert [line[0] for line in lines] == [AUDIT_RUN, FINDINGS_RUN, "total"]
    assert lines[2][1:12] == [
        "items",
        "5",
        "right",
        "3",
        "wrong",
        "1",
        "withheld",
        "1",
        "answers",
        "found",
        "3/4",
    ]


def test_json_prints_the_same_numbers(
    store: LocalRunStore, tmp_path: Path, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path, AUDIT_RUN, RECORDS)

    code, out, err = score(capsys, benchmarks, AUDIT_RUN, "--json")

    assert code == 0, err
    document = json.loads(out)
    [run] = document["runs"]
    assert run["run"] == AUDIT_RUN
    assert {k: run[k] for k in ("items", "right", "wrong", "withheld", "answers", "found")} == {
        "items": 4,
        "right": 2,
        "wrong": 1,
        "withheld": 1,
        "answers": 2,
        "found": 2,
    }
    assert run["recall"] == 1.0
    assert run["precision"] == pytest.approx(2 / 3)
    assert run["recall_findings_kind"] == 1.0
    assert run["recall_hardening_kind"] == 1.0
    assert document["total"] == {k: v for k, v in run.items() if k != "run"}


def test_an_unknown_run_id_exits_1_with_one_line(
    benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = score(capsys, benchmarks, "no-such-run")

    assert code == 1
    assert out == ""
    assert err.splitlines() == ["run 'no-such-run' does not exist"]


@pytest.mark.parametrize("status", [RunStatus.FAILED, RunStatus.STOPPED, RunStatus.RUNNING])
def test_a_run_that_did_not_succeed_exits_1_with_one_line(
    store: LocalRunStore,
    tmp_path: Path,
    benchmarks: Path,
    capsys: pytest.CaptureFixture[str],
    status: RunStatus,
) -> None:
    record_audit_run(store, tmp_path, AUDIT_RUN, RECORDS, status=status)

    code, out, err = score(capsys, benchmarks, AUDIT_RUN)

    assert code == 1
    assert out == ""
    assert len(err.splitlines()) == 1
    assert "did not succeed" in err


def test_a_run_with_neither_audit_records_nor_findings_exits_1_with_one_line(
    store: LocalRunStore, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_run(store, run_id=AUDIT_RUN, project=CASE, with_result=False)

    code, out, err = score(capsys, benchmarks, AUDIT_RUN)

    assert code == 1
    assert out == ""
    assert err.splitlines() == [f"run '{AUDIT_RUN}' has neither audit records nor findings"]


def test_an_audit_node_without_a_findings_file_has_no_audit_records(
    store: LocalRunStore, tmp_path: Path, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path, AUDIT_RUN, None)

    code, _, err = score(capsys, benchmarks, AUDIT_RUN)

    assert code == 1
    assert "neither audit records nor findings" in err


def test_a_project_without_dev_answers_exits_1_with_one_line(
    store: LocalRunStore, tmp_path: Path, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path, AUDIT_RUN, RECORDS, project="other")

    code, out, err = score(capsys, benchmarks, AUDIT_RUN)

    assert code == 1
    assert out == ""
    assert err.splitlines() == [f"run '{AUDIT_RUN}' has no dev answers for its project"]


def test_one_bad_run_prints_no_line_for_the_good_one(
    store: LocalRunStore, tmp_path: Path, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path, AUDIT_RUN, RECORDS)

    code, out, err = score(capsys, benchmarks, AUDIT_RUN, "no-such-run")

    assert (code, out) == (1, "")
    assert len(err.splitlines()) == 1


def test_the_command_has_no_option_for_another_set(
    benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for option in ("--set", "--data-root", "--holdout"):
        with pytest.raises(SystemExit) as stopped:
            main([option, "holdout", AUDIT_RUN], benchmarks=benchmarks)
        assert stopped.value.code == 2, f"{option} must not be accepted"
    capsys.readouterr()


def test_nothing_the_command_prints_holds_a_file_or_an_id_of_an_answer(
    store: LocalRunStore, tmp_path: Path, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path, AUDIT_RUN, RECORDS)
    record_audit_run(store, tmp_path, "20261127-010000-bbbb", RECORDS, project="other")
    record_findings_run(
        store, run_id=FINDINGS_RUN, project=CASE, findings=(located(SECRET_FILE, 22),)
    )
    broken = benchmarks / "dev" / "vulnerabilities" / "broken.json"
    broken.write_text("{", encoding="utf-8")
    runs = (
        [AUDIT_RUN],
        [AUDIT_RUN, "--json"],
        [AUDIT_RUN, FINDINGS_RUN],
        ["20261127-010000-bbbb"],
        ["no-such-run"],
    )

    seen = ""
    for arguments in runs:
        _, out, err = score(capsys, benchmarks, *arguments)
        seen += out + err
    broken.unlink()
    _, out, err = score(capsys, benchmarks, "20261127-010000-bbbb")
    seen += out + err

    assert seen, "the commands printed nothing to check"
    for secret in (*SECRET_IDS, SECRET_FILE, "secret_routes", SECRET_CLASS, "CWE-"):
        assert secret not in seen, f"{secret!r} must not be printed"


def test_an_answer_file_that_cannot_be_read_is_reported_without_its_name(
    store: LocalRunStore, tmp_path: Path, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path, AUDIT_RUN, RECORDS)
    (benchmarks / "dev" / "vulnerabilities" / "brokencase.json").write_text("{", encoding="utf-8")

    code, out, err = score(capsys, benchmarks, AUDIT_RUN)

    assert (code, out) == (1, "")
    assert err.splitlines() == ["the dev answers cannot be read"]


def test_the_module_runs_as_a_command_and_reports_an_unknown_run(
    muninn_home: Path,
) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "benchmarks.audit.score", "no-such-run"],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "MUNINN_HOME": str(muninn_home)},
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 1
    assert done.stdout == ""
    assert done.stderr.splitlines() == ["run 'no-such-run' does not exist"]
