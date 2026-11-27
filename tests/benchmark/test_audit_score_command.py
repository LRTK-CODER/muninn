import json
import os
import subprocess
import sys
from dataclasses import replace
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
from muninn.core.results import AuditOutput, Finding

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


def reading(
    *,
    items: int,
    right: int,
    wrong: int,
    withheld: int,
    found: str,
    recall: str,
    precision: str,
    f3: str,
    findings_kind: str,
    hardening_kind: str,
) -> list[str]:
    return [
        "items", str(items), "right", str(right), "wrong", str(wrong), "withheld", str(withheld),
        "answers", "found", found, "recall", recall, "precision", precision, "F3", f3,
        "recall", "findings-kind", findings_kind, "hardening-kind", hardening_kind,
    ]  # fmt: skip


AUDIT_BY_SINK = reading(
    items=4, right=1, wrong=2, withheld=1, found="1/2", recall="50.0%", precision="33.3%",
    f3="0.476", findings_kind="100.0%", hardening_kind="0.0%",
)  # fmt: skip
AUDIT_BY_ANY_PLACE = reading(
    items=4, right=2, wrong=1, withheld=1, found="2/2", recall="100.0%", precision="66.7%",
    f3="0.952", findings_kind="100.0%", hardening_kind="100.0%",
)  # fmt: skip


def test_an_audit_run_prints_its_two_readings_and_the_total_of_each(
    store: LocalRunStore, tmp_path: Path, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path, AUDIT_RUN, RECORDS)

    code, out, err = score(capsys, benchmarks, AUDIT_RUN)

    assert code == 0, err
    sink_line, place_line, total_sink, total_place = out.splitlines()
    assert words(sink_line) == [AUDIT_RUN, "by", "sink", *AUDIT_BY_SINK]
    assert words(place_line) == [AUDIT_RUN, "by", "any", "place", *AUDIT_BY_ANY_PLACE]
    assert words(total_sink) == ["total", "by", "sink", *AUDIT_BY_SINK]
    assert words(total_place) == ["total", "by", "any", "place", *AUDIT_BY_ANY_PLACE]
    assert err == ""


def test_a_findings_run_is_read_by_its_location_and_by_its_evidence(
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
    sink_line, place_line, _, _ = out.splitlines()
    assert words(sink_line) == [
        FINDINGS_RUN,
        "by",
        "sink",
        *reading(
            items=3, right=0, wrong=3, withheld=0, found="0/2", recall="0.0%", precision="0.0%",
            f3="0.000", findings_kind="0.0%", hardening_kind="0.0%",
        ),
    ]  # fmt: skip
    assert words(place_line) == [
        FINDINGS_RUN,
        "by",
        "any",
        "place",
        *reading(
            items=3, right=1, wrong=2, withheld=0, found="1/2", recall="50.0%", precision="33.3%",
            f3="0.476", findings_kind="100.0%", hardening_kind="0.0%",
        ),
    ]  # fmt: skip


def test_a_record_without_a_trace_is_read_at_its_first_evidence_entry(
    store: LocalRunStore, tmp_path: Path, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    untraced = {
        "verdict": "confirmed",
        "trace": [],
        "evidence": [{"file": SECRET_FILE, "line": 22}, {"file": SECRET_FILE, "line": 500}],
    }
    unplaced = {"verdict": "confirmed", "trace": [{"file": SECRET_FILE}], "evidence": []}
    record_audit_run(store, tmp_path, AUDIT_RUN, [untraced, unplaced])

    code, out, err = score(capsys, benchmarks, AUDIT_RUN)

    assert code == 0, err
    sink_line, place_line, _, _ = out.splitlines()
    assert words(sink_line)[1:12] == [
        "by", "sink", "items", "2", "right", "1", "wrong", "1", "withheld", "0", "answers",
    ]  # fmt: skip
    assert words(place_line)[2:13] == [
        "any", "place", "items", "2", "right", "1", "wrong", "1", "withheld", "0", "answers",
    ]  # fmt: skip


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
    assert [(line[0], " ".join(line[1 : 3 if line[2] == "sink" else 4])) for line in lines] == [
        (AUDIT_RUN, "by sink"),
        (AUDIT_RUN, "by any place"),
        (FINDINGS_RUN, "by sink"),
        (FINDINGS_RUN, "by any place"),
        ("total", "by sink"),
        ("total", "by any place"),
    ]
    assert lines[4][3:14] == [
        "items", "5", "right", "2", "wrong", "2", "withheld", "1", "answers", "found", "2/4",
    ]  # fmt: skip
    assert lines[5][4:15] == [
        "items", "5", "right", "3", "wrong", "1", "withheld", "1", "answers", "found", "3/4",
    ]  # fmt: skip


def test_json_holds_both_readings_for_each_run_and_for_the_total(
    store: LocalRunStore, tmp_path: Path, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path, AUDIT_RUN, RECORDS)

    code, out, err = score(capsys, benchmarks, AUDIT_RUN, "--json")

    assert code == 0, err
    document = json.loads(out)
    [run] = document["runs"]
    assert run["run"] == AUDIT_RUN
    counted = ("items", "right", "wrong", "withheld", "answers", "found")
    assert {k: run["by_sink"][k] for k in counted} == {
        "items": 4,
        "right": 1,
        "wrong": 2,
        "withheld": 1,
        "answers": 2,
        "found": 1,
    }
    assert {k: run["by_any_place"][k] for k in counted} == {
        "items": 4,
        "right": 2,
        "wrong": 1,
        "withheld": 1,
        "answers": 2,
        "found": 2,
    }
    assert run["by_sink"]["recall"] == 0.5
    assert run["by_sink"]["precision"] == pytest.approx(1 / 3)
    assert run["by_sink"]["recall_findings_kind"] == 1.0
    assert run["by_sink"]["recall_hardening_kind"] == 0.0
    assert run["by_any_place"]["recall"] == 1.0
    assert run["by_any_place"]["precision"] == pytest.approx(2 / 3)
    assert run["by_any_place"]["recall_hardening_kind"] == 1.0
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


def test_an_audit_run_with_a_human_message_is_left_out_with_one_line(
    store: LocalRunStore, tmp_path: Path, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path, AUDIT_RUN, RECORDS)
    store.append_message(
        AUDIT_RUN, "audit", {"role": "user", "content": "look at the admin routes"}
    )

    code, out, err = score(capsys, benchmarks, AUDIT_RUN)

    assert code == 1
    assert out == ""
    assert err.splitlines() == [f"run {AUDIT_RUN} has a human message in audit, so it is left out"]


def test_a_findings_run_with_a_human_message_is_left_out_with_one_line(
    store: LocalRunStore, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_findings_run(
        store,
        run_id=FINDINGS_RUN,
        project=CASE,
        findings=(located(SECRET_FILE, 22),),
        human_message=True,
    )

    code, out, err = score(capsys, benchmarks, FINDINGS_RUN)

    assert code == 1
    assert out == ""
    assert err.splitlines() == [
        f"run {FINDINGS_RUN} has a human message in list, so it is left out"
    ]


def test_a_run_made_by_node_chat_is_left_out_with_one_line(
    store: LocalRunStore, tmp_path: Path, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path, AUDIT_RUN, RECORDS)
    run = store.get_run(AUDIT_RUN)
    store.save_run(replace(run, note=f"update by chat with audit of {FINDINGS_RUN}"))

    code, out, err = score(capsys, benchmarks, AUDIT_RUN)

    assert code == 1
    assert out == ""
    assert len(err.splitlines()) == 1
    assert "so it is left out" in err


def audit_result(records: dict[str, int], *, run_status: str = "incomplete") -> dict[str, Any]:
    return AuditOutput(
        run_status=run_status,
        incomplete_reason="hunting_time_exhausted",
        records=records,
        subagents=1,
        ledger=None,
        findings=None,
        files=[],
    ).to_json()


def test_a_succeeded_audit_node_whose_result_holds_no_record_is_scored_with_zero_items(
    store: LocalRunStore, tmp_path: Path, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path, AUDIT_RUN, None)
    store.write_node_result(AUDIT_RUN, "audit", audit_result({}))

    code, out, err = score(capsys, benchmarks, AUDIT_RUN)

    assert code == 0, err
    sink_line, place_line, _, _ = out.splitlines()
    zero = reading(
        items=0, right=0, wrong=0, withheld=0, found="0/2", recall="0.0%", precision="n/a",
        f3="0.000", findings_kind="0.0%", hardening_kind="0.0%",
    )  # fmt: skip
    assert words(sink_line) == [AUDIT_RUN, "by", "sink", *zero]
    assert words(place_line) == [AUDIT_RUN, "by", "any", "place", *zero]


def test_the_counts_of_zero_in_a_result_are_no_record_either(
    store: LocalRunStore, tmp_path: Path, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path, AUDIT_RUN, None)
    zeros = {"confirmed": 0, "needs_validation": 0, "rejected": 0}
    store.write_node_result(AUDIT_RUN, "audit", audit_result(zeros))

    code, _, err = score(capsys, benchmarks, AUDIT_RUN)

    assert code == 0, err


def test_a_succeeded_audit_node_whose_result_counts_records_but_has_no_file_stays_an_error(
    store: LocalRunStore, tmp_path: Path, benchmarks: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path, AUDIT_RUN, None)
    store.write_node_result(AUDIT_RUN, "audit", audit_result({"needs_validation": 2}))

    code, out, err = score(capsys, benchmarks, AUDIT_RUN)

    assert (code, out) == (1, "")
    assert len(err.splitlines()) == 1
    assert "findings.json" in err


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
    succeeding = (
        [AUDIT_RUN],
        [AUDIT_RUN, "--json"],
        [AUDIT_RUN, FINDINGS_RUN],
        [FINDINGS_RUN, "--json"],
    )
    failing = (["20261127-010000-bbbb"], ["no-such-run"])

    seen = ""
    for arguments in succeeding:
        code, out, err = score(capsys, benchmarks, *arguments)
        assert (code, err) == (0, ""), f"{arguments} must succeed before its output is checked"
        assert out, f"{arguments} printed nothing to check"
        seen += out
    for arguments in failing:
        code, out, err = score(capsys, benchmarks, *arguments)
        assert code == 1, f"{arguments} must fail"
        seen += out + err
    (benchmarks / "dev" / "vulnerabilities" / "broken.json").write_text("{", encoding="utf-8")
    code, out, err = score(capsys, benchmarks, AUDIT_RUN)
    assert code == 1, "an unreadable answer file must fail the command"
    seen += out + err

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
