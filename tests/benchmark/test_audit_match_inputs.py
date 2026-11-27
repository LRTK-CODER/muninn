import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from audit_fixtures import needs_validation_record, rejected_record
from benchmark.audit_run_support import RUN_ID, record_audit_run
from benchmarks.audit.cli import main
from benchmarks.audit.match_inputs import write_match_inputs
from muninn.adapters.run_store import LocalRunStore

REPO = Path(__file__).resolve().parents[2]


def titled(title: str, verdict: str = "needs_validation") -> dict[str, Any]:
    record = needs_validation_record() if verdict == "needs_validation" else rejected_record()
    return {
        **record,
        "title": title,
        "description": f"About {title}",
        "secret": "not for the matcher",
    }


@pytest.fixture
def store(muninn_home: Path) -> LocalRunStore:
    return LocalRunStore(muninn_home)


@pytest.fixture
def reference(tmp_path: Path) -> Path:
    path = tmp_path / "reference.json"
    records = [titled("Lead one"), titled("Not a lead", "rejected"), titled("Lead two")]
    path.write_text(json.dumps({"findings": records}), encoding="utf-8")
    return path


@pytest.fixture
def findings(tmp_path: Path) -> Path:
    path = tmp_path / "findings.json"
    path.write_text(json.dumps([titled("Record one")]), encoding="utf-8")
    return path


def lists_of(prompt: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    _head, rest = prompt.split("\nLIST A\n")
    list_a, list_b = rest.split("\n\nLIST B\n")
    return json.loads(list_a), json.loads(list_b)


@pytest.mark.parametrize("reference_side", ["A", "B"])
def test_the_assignment_names_the_list_that_holds_the_reference_notes(
    reference: Path, findings: Path, tmp_path: Path, reference_side: str
) -> None:
    out = tmp_path / "out"

    counts = write_match_inputs(reference, findings, out, reference_is_a=reference_side == "A")

    prompt = (out / "prompt.txt").read_text(encoding="utf-8")
    list_a, list_b = lists_of(prompt)
    titles = {"A": [n["title"] for n in list_a], "B": [n["title"] for n in list_b]}
    other_side = "B" if reference_side == "A" else "A"
    assert titles[reference_side] == ["Lead one", "Lead two"]
    assert titles[other_side] == ["Record one"]
    assert [n["id"] for n in list_a] == [f"A{i}" for i in range(1, len(list_a) + 1)]
    assignment = json.loads((out / "assignment.json").read_text(encoding="utf-8"))
    assert assignment["reference"] == reference_side
    assert counts == (len(list_a), len(list_b), len(prompt))


def test_a_note_carries_nothing_but_its_title_description_and_trace(
    reference: Path, findings: Path, tmp_path: Path
) -> None:
    write_match_inputs(reference, findings, tmp_path / "out", reference_is_a=True)

    prompt = (tmp_path / "out" / "prompt.txt").read_text(encoding="utf-8")
    [first, _] = lists_of(prompt)[0]
    assert sorted(first) == ["description", "id", "title", "trace"]
    assert sorted(first["trace"][0]) == ["description", "file", "kind", "line", "scope"]
    assert "not for the matcher" not in prompt


def test_match_inputs_command_writes_the_lists_for_the_findings_of_a_run(
    store: LocalRunStore,
    reference: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    record_audit_run(store, tmp_path)
    out = tmp_path / "match"

    assert main(["match-inputs", str(reference), RUN_ID, str(out)]) == 0

    list_a, list_b = lists_of((out / "prompt.txt").read_text(encoding="utf-8"))
    assert sorted([len(list_a), len(list_b)]) == [2, 2]
    assert capsys.readouterr().out.startswith(
        f"list A: {len(list_a)} notes, list B: {len(list_b)} notes"
    )
    assert json.loads((out / "assignment.json").read_text(encoding="utf-8"))["reference"] in "AB"


def test_match_inputs_command_exits_1_when_the_run_has_no_findings_file(
    store: LocalRunStore, reference: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path)
    folder = store.node_output(RUN_ID, "audit")
    assert folder is not None
    (folder / "findings.json").unlink()

    assert main(["match-inputs", str(reference), RUN_ID, str(tmp_path / "match")]) == 1

    captured = capsys.readouterr()
    assert (captured.out, captured.err) == (
        "",
        f"error: run {RUN_ID} has no findings.json in its output folder\n",
    )


def test_match_inputs_command_exits_1_when_the_reference_cannot_be_read(
    store: LocalRunStore, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path)
    missing = tmp_path / "nothing.json"

    assert main(["match-inputs", str(missing), RUN_ID, str(tmp_path / "match")]) == 1

    assert capsys.readouterr().err == f"error: cannot read the findings in {missing}\n"


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        ({"results": []}, "is not a list of records or an object with a findings list"),
        ({"findings": "none"}, "is not a list of records or an object with a findings list"),
        ("text", "is not a list of records or an object with a findings list"),
        ([titled("Lead one"), "not a record"], "has an entry that is not an object"),
        ({"findings": [3]}, "has an entry that is not an object"),
    ],
    ids=[
        "no findings key",
        "findings is not a list",
        "a string",
        "entry in a list",
        "entry in object",
    ],
)
def test_match_inputs_command_exits_1_for_a_findings_file_of_an_unsupported_shape(
    store: LocalRunStore,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    content: Any,
    problem: str,
) -> None:
    record_audit_run(store, tmp_path)
    reference = tmp_path / "reference.json"
    reference.write_text(json.dumps(content), encoding="utf-8")
    out = tmp_path / "match"

    assert main(["match-inputs", str(reference), RUN_ID, str(out)]) == 1

    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", f"error: the findings in {reference} {problem}\n")
    assert not out.exists(), "nothing is written for an unusable list"


def test_the_module_prints_the_tables_when_run_with_python_dash_m(
    store: LocalRunStore, tmp_path: Path, muninn_home: Path
) -> None:
    record_audit_run(store, tmp_path)

    done = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "benchmarks.audit", "table", RUN_ID],
        cwd=REPO,
        env={**os.environ, "MUNINN_HOME": str(muninn_home)},
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    assert "| time | 14.7 min |" in done.stdout
