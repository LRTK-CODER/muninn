import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from audit_fixtures import ALL_REFS, needs_validation_record
from benchmark.audit_run_support import (
    DEFAULT_RESULT,
    OTHER_RUN_ID,
    RUN_ID,
    Sub,
    deferred_unit,
    record_audit_run,
)
from benchmarks.audit.cli import main
from benchmarks.audit.match_inputs import write_match_inputs
from muninn.adapters.run_store import LocalRunStore
from muninn.core.models import NodeRun, NodeStatus


def titled(title: str) -> dict[str, Any]:
    return {**needs_validation_record(), "title": title, "description": f"About {title}"}


REASON = "The mandatory 10-minute hunting window expired."
FIRST_TABLE = (
    """\
| | demo | shynet |
|---|---|---|
| run | `20261127-001039-a825` | `20261127-003735-9f59` |
| time | 14.7 min | 15.0 min |
| `needs_validation` records | 2 | 2 |
| model calls of the main agent | 3 | 5 |
| sub-agents | 8 | 2 |
| cost | $0.29 (api) | $0.26 (api) |
| units deferred for the limit | 2 | 1 |
| end | `incomplete` | `incomplete` |
"""
    + f"| reason | {REASON} | {REASON} |\n"
)

SECOND_TABLE = """\
| | demo | shynet |
|---|---|---|
| candidate validation | 2 verifiers in 1.8 min | 1 verifier in 1.0 min |
| record verification | 2 verifiers in 0.8 min | none |
"""


@pytest.fixture
def store(muninn_home: Path) -> LocalRunStore:
    return LocalRunStore(muninn_home)


@pytest.fixture
def two_runs(store: LocalRunStore, tmp_path: Path) -> None:
    record_audit_run(store, tmp_path)
    record_audit_run(
        store,
        tmp_path,
        run_id=OTHER_RUN_ID,
        project="shynet",
        model_calls=5,
        conversation_seconds=900,
        node_cost=0.26,
        subs=(Sub("candidate-verifier-1", 100, 160), Sub("hunter-a", 10, 50)),
        ledger=[deferred_unit("unit-1", ALL_REFS[0], "hunting_time_over")],
    )


def run_findings(store: LocalRunStore, run_id: str) -> Path:
    return (store.node_output(run_id, "audit") or Path("missing")) / "findings.json"


def matcher_folder(
    folder: Path,
    store: LocalRunStore,
    run_id: str,
    *,
    reference: str,
    pairs: int,
    unpaired_reference: int,
    unpaired_run: int,
) -> Path:
    """The folder match-inputs writes for the findings of the run, with the answer of a matcher
    that pairs the first `pairs` notes of each list in order and leaves the others alone."""
    reference_file = folder / "reference.json"
    folder.mkdir(parents=True)
    notes = [titled(f"Lead {n}") for n in range(1, pairs + unpaired_reference + 1)]
    reference_file.write_text(json.dumps({"findings": notes}), encoding="utf-8")
    write_match_inputs(
        reference_file, run_findings(store, run_id), folder, reference_is_a=reference == "A"
    )
    sizes = {
        reference: pairs + unpaired_reference,
        "B" if reference == "A" else "A": pairs + unpaired_run,
    }
    answer = {
        "pairs": [{"a": f"A{n}", "b": f"B{n}", "reason": "same"} for n in range(1, pairs + 1)],
        "unpaired_a": [f"A{n}" for n in range(pairs + 1, sizes["A"] + 1)],
        "unpaired_b": [f"B{n}" for n in range(pairs + 1, sizes["B"] + 1)],
    }
    path = folder / "answer.txt"
    path.write_text(f"```json\n{json.dumps(answer, indent=1)}\n```\n", encoding="utf-8")
    return path


def test_table_prints_one_column_for_each_run_and_then_what_the_verifier_tools_did(
    two_runs: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["table", RUN_ID, OTHER_RUN_ID]) == 0

    assert capsys.readouterr().out == FIRST_TABLE + "\n" + SECOND_TABLE


def test_table_fills_the_matcher_rows_only_for_the_run_that_has_an_answer(
    two_runs: None,
    store: LocalRunStore,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    answer = matcher_folder(
        tmp_path / "match",
        store,
        RUN_ID,
        reference="A",
        pairs=1,
        unpaired_reference=2,
        unpaired_run=1,
    )

    assert main(["table", RUN_ID, OTHER_RUN_ID, "--match", f"{RUN_ID}={answer}"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert "| leads matched | 1 of 3 | n/a |" in lines
    assert "| records that match no lead | 1 | n/a |" in lines
    assert (
        lines.index("| leads matched | 1 of 3 | n/a |")
        == lines.index("| time | 14.7 min | 15.0 min |") + 1
    )


def test_table_reads_the_leads_from_list_b_when_the_reference_is_list_b(
    two_runs: None,
    store: LocalRunStore,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    answer = matcher_folder(
        tmp_path / "match",
        store,
        RUN_ID,
        reference="B",
        pairs=1,
        unpaired_reference=4,
        unpaired_run=1,
    )

    assert main(["table", RUN_ID, "--match", f"{RUN_ID}={answer}"]) == 0

    out = capsys.readouterr().out
    assert "| leads matched | 1 of 5 |" in out
    assert "| records that match no lead | 1 |" in out


def test_table_leaves_the_matcher_rows_out_without_an_answer(
    two_runs: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["table", RUN_ID]) == 0

    out = capsys.readouterr().out
    assert "leads matched" not in out
    assert "match no lead" not in out


def test_table_refuses_an_answer_that_puts_one_note_in_two_pairs(
    two_runs: None,
    store: LocalRunStore,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    answer = matcher_folder(
        tmp_path / "match",
        store,
        RUN_ID,
        reference="A",
        pairs=2,
        unpaired_reference=0,
        unpaired_run=0,
    )
    edit_answer(answer, lambda content: content["pairs"][1].update(a="A1"))

    assert main(["table", RUN_ID, "--match", f"{RUN_ID}={answer}"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "error: the answer names note A1 more than once\n"


def test_table_refuses_an_answer_file_with_no_assignment_beside_it(
    two_runs: None,
    store: LocalRunStore,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    answer = matcher_folder(
        tmp_path / "match",
        store,
        RUN_ID,
        reference="A",
        pairs=1,
        unpaired_reference=0,
        unpaired_run=1,
    )
    (answer.parent / "assignment.json").unlink()

    assert main(["table", RUN_ID, "--match", f"{RUN_ID}={answer}"]) == 1

    assert capsys.readouterr().err.startswith("error: ")


def test_table_refuses_an_assignment_that_does_not_name_the_findings_files(
    two_runs: None,
    store: LocalRunStore,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    answer = matcher_folder(
        tmp_path / "match",
        store,
        RUN_ID,
        reference="A",
        pairs=1,
        unpaired_reference=0,
        unpaired_run=1,
    )
    assignment = answer.parent / "assignment.json"
    assignment.write_text(json.dumps({"reference": "A"}), encoding="utf-8")

    assert main(["table", RUN_ID, "--match", f"{RUN_ID}={answer}"]) == 1

    assert capsys.readouterr().err == (
        f"error: {assignment} does not name the findings file of each list and the reference list\n"
    )


def test_table_refuses_an_answer_that_holds_no_json(
    two_runs: None,
    store: LocalRunStore,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    answer = matcher_folder(
        tmp_path / "match",
        store,
        RUN_ID,
        reference="A",
        pairs=1,
        unpaired_reference=0,
        unpaired_run=1,
    )
    answer.write_text("I could not pair these.\n", encoding="utf-8")

    assert main(["table", RUN_ID, "--match", f"{RUN_ID}={answer}"]) == 1

    assert (
        capsys.readouterr().err
        == f"error: {answer} holds no JSON object that is a matcher answer\n"
    )


def test_table_refuses_a_match_for_a_run_it_does_not_print(
    two_runs: None,
    store: LocalRunStore,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    answer = matcher_folder(
        tmp_path / "match",
        store,
        RUN_ID,
        reference="A",
        pairs=1,
        unpaired_reference=0,
        unpaired_run=1,
    )

    assert main(["table", RUN_ID, "--match", f"{OTHER_RUN_ID}={answer}"]) == 1

    assert (
        capsys.readouterr().err
        == f"error: --match names run {OTHER_RUN_ID}, which is not in the table\n"
    )


def test_table_says_n_a_for_a_run_with_no_result_and_no_ledger(
    store: LocalRunStore, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path, result=None)
    (store.node_output(RUN_ID, "audit") or tmp_path).joinpath("coverage-ledger.json").unlink()

    assert main(["table", RUN_ID]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert "| `needs_validation` records | n/a |" in lines
    assert "| units deferred for the limit | n/a |" in lines
    assert "| end | no result |" in lines


def test_a_ledger_that_cannot_be_read_does_not_stop_the_table_of_the_other_runs(
    two_runs: None, store: LocalRunStore, capsys: pytest.CaptureFixture[str]
) -> None:
    (store.node_output(RUN_ID, "audit") or Path("missing")).joinpath(
        "coverage-ledger.json"
    ).write_text("{not json", encoding="utf-8")

    assert main(["table", RUN_ID, OTHER_RUN_ID]) == 0

    assert "| units deferred for the limit | n/a | 1 |" in capsys.readouterr().out.splitlines()


def test_a_pipe_in_a_cell_is_escaped_so_that_it_stays_in_its_cell(
    store: LocalRunStore, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result = {**DEFAULT_RESULT, "incomplete_reason": "stopped | the next run is not this one"}
    record_audit_run(store, tmp_path, result=result, project="demo")
    record_audit_run(store, tmp_path, run_id=OTHER_RUN_ID, project="shynet")

    assert main(["table", RUN_ID, OTHER_RUN_ID]) == 0

    lines = capsys.readouterr().out.splitlines()
    reason = next(line for line in lines if line.startswith("| reason |"))
    assert reason.startswith("| reason | stopped \\| the next run is not this one | ")
    for line in lines:
        if line:
            assert line.replace("\\|", "").count("|") == 4, f"cells of {line!r}"


def test_the_table_says_in_words_that_no_verifier_of_a_tool_finished(
    store: LocalRunStore, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    subs = (Sub("candidate-verifier-1", 100, None), Sub("candidate-verifier-2", 110, None))
    record_audit_run(store, tmp_path, subs=subs)

    assert main(["table", RUN_ID]) == 0

    out = capsys.readouterr().out.splitlines()
    assert "| candidate validation | 2 verifiers, none finished |" in out


def edit_answer(answer: Path, change: Callable[[dict[str, Any]], None]) -> None:
    text = answer.read_text(encoding="utf-8")
    content = json.loads(text[text.index("{") : text.rindex("}") + 1])
    change(content)
    answer.write_text(json.dumps(content), encoding="utf-8")


def drop_b2(content: dict[str, Any]) -> None:
    content["unpaired_b"].remove("B2")


def name_b9(content: dict[str, Any]) -> None:
    content["unpaired_b"].append("B9")


def move_b2_to_the_a_side(content: dict[str, Any]) -> None:
    content["unpaired_b"].remove("B2")
    content["unpaired_a"].append("B2")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (drop_b2, "error: the answer does not name note B2\n"),
        (name_b9, "error: the answer names note B9, which list B does not have\n"),
        (move_b2_to_the_a_side, "error: the answer names note B2, which list A does not have\n"),
    ],
    ids=["a note left out", "a note that no list has", "a note on the wrong side"],
)
def test_table_refuses_an_answer_that_does_not_cover_both_lists(
    two_runs: None,
    store: LocalRunStore,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    change: Callable[[dict[str, Any]], None],
    message: str,
) -> None:
    answer = matcher_folder(
        tmp_path / "match",
        store,
        RUN_ID,
        reference="A",
        pairs=1,
        unpaired_reference=2,
        unpaired_run=1,
    )
    edit_answer(answer, change)

    assert main(["table", RUN_ID, "--match", f"{RUN_ID}={answer}"]) == 1

    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", message)


def test_table_refuses_an_answer_when_a_findings_file_of_the_assignment_cannot_be_read(
    two_runs: None,
    store: LocalRunStore,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = tmp_path / "match"
    answer = matcher_folder(
        folder, store, RUN_ID, reference="A", pairs=1, unpaired_reference=2, unpaired_run=1
    )
    (folder / "reference.json").unlink()

    assert main(["table", RUN_ID, "--match", f"{RUN_ID}={answer}"]) == 1

    captured = capsys.readouterr()
    assert (captured.out, captured.err) == (
        "",
        f"error: cannot read the findings in {folder / 'reference.json'}\n",
    )


def test_table_refuses_an_answer_made_for_the_records_of_another_run(
    store: LocalRunStore, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path)
    other = [titled("Another record"), titled("A second one")]
    record_audit_run(store, tmp_path, run_id=OTHER_RUN_ID, findings=other)
    answer = matcher_folder(
        tmp_path / "match",
        store,
        OTHER_RUN_ID,
        reference="A",
        pairs=1,
        unpaired_reference=2,
        unpaired_run=1,
    )

    assert main(["table", RUN_ID, "--match", f"{RUN_ID}={answer}"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"error: the answer was made for other records than the findings.json of run {RUN_ID}: "
        f"list B is {run_findings(store, OTHER_RUN_ID)}\n"
    )


def test_table_reads_the_answer_made_for_a_run_from_the_copy_of_its_findings(
    two_runs: None,
    store: LocalRunStore,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / "findings.json").write_bytes(run_findings(store, RUN_ID).read_bytes())
    folder = tmp_path / "match"
    answer = matcher_folder(
        folder, store, RUN_ID, reference="A", pairs=1, unpaired_reference=2, unpaired_run=1
    )
    assignment = json.loads((folder / "assignment.json").read_text(encoding="utf-8"))
    assignment["B"] = str(copy / "findings.json")
    (folder / "assignment.json").write_text(json.dumps(assignment), encoding="utf-8")

    assert main(["table", RUN_ID, "--match", f"{RUN_ID}={answer}"]) == 0

    assert "| leads matched | 1 of 3 |" in capsys.readouterr().out


@pytest.mark.parametrize(
    "arguments", [["table", "20261127-999999-ffff"], ["facts", "20261127-999999-ffff"]]
)
def test_an_unknown_run_id_exits_1_with_one_line(
    store: LocalRunStore, arguments: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(arguments) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "error: run 20261127-999999-ffff does not exist\n"


def test_a_run_with_no_audit_node_exits_1_with_one_line(
    store: LocalRunStore, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record_audit_run(store, tmp_path)
    store.save_node_run(
        NodeRun(
            run_id=RUN_ID, node_id="audit", position=0, kind="agent", status=NodeStatus.SUCCEEDED
        )
    )

    assert main(["table", RUN_ID]) == 1

    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", f"error: run {RUN_ID} has no audit node\n")


def test_facts_prints_the_record_of_the_run_as_json(
    two_runs: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["facts", RUN_ID]) == 0

    facts: dict[str, Any] = json.loads(capsys.readouterr().out)
    assert facts["project"] == "demo"
    assert facts["run_id"] == RUN_ID
    assert facts["options"] == {
        "model": "openai:gpt-6-luna",
        "bookkeeping": "muninn",
        "hunting_minutes": 10.0,
        "max_subagents": 8,
        "critic_rounds": 2,
    }
    assert facts["records"] == {"confirmed": 0, "needs_validation": 2, "rejected": 1}
    assert facts["cost"] == "$0.29 (api)"
    assert facts["deferred_units"] == 2
    assert facts["candidate_verifiers"] == {"verifiers": 2, "seconds": 107.0}
    assert facts["phases"][0] == {"name": "reconnaissance", "starts_at": 18.0, "ends_at": 71.0}
