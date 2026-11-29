import json
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from langchain_core.tools import BaseTool, StructuredTool

from audit_fixtures import (
    ADMIN_REFS,
    ROUTER_REFS,
    UNUSUAL_REFS,
    ledger_unit,
    needs_node,
    needs_validation_record,
    new_unit_arguments,
    rejected_record,
    source_check,
)
from muninn.adapters.node_scripts import NodeSkillScripts
from muninn.core.audit import NOT_RUN, ScriptRun
from muninn.core.errors import ToolUnavailableError
from muninn.core.skills import skill_path
from muninn.flow.audit import SPAWN_TOOL, main_tools
from muninn.flow.folders import Folders, Root
from muninn.flow.ledger_tools import KEPT_FILES, LedgerTools
from muninn.flow.replies import Replies

OUTPUT = "/output"
LEDGER = "coverage-ledger.json"
FINDINGS = "findings.json"

TOOLS_OF_AGENT_BOOKKEEPING = {
    "list_files": "List the entries of a directory under /target, /skills/security-audit, "
    "/output. Directories end with a slash.",
    "read_file": "Read a text file under /target, /skills/security-audit, /output, with 1-based "
    "line numbers. Use start_line and end_line to read a range.",
    "grep": "Search a file, or the files under a directory, under /target, "
    "/skills/security-audit, /output with a Python regular expression. Returns path:line:text "
    "for each match.",
    "write_file": "Write a whole text file under /output, replacing it if it exists. Missing "
    "parent folders are created.",
    "edit_file": "In a text file under /output, replace the one exact occurrence of old_string "
    "with new_string. old_string must occur exactly once.",
    "validate_coverage_ledger": "Run the skill's validate-coverage-ledger.cjs on "
    "/output/coverage-ledger.json. Returns its exit code and output.",
    "validate_findings": "Run the skill's validate-findings.cjs on /output/findings.json. "
    "Returns its exit code and output.",
    "coverage_id": "The coverage ID of a unit by the skill's rule. canonical_refs is an object "
    "of strings with surface, boundary, subsystem and attack_class, and lifecycle when the unit "
    "uses it.",
    "sort_coverage_ledger": "Rewrite /output/coverage-ledger.json with its units in the order "
    "the validator requires, by coverage_id.",
}
LEDGER_TOOLS = (
    "ledger_overview",
    "add_units",
    "apply_reply",
    "update_unit",
    "reassign_unit",
    "put_record",
    "remove_record",
)


class Setup:
    def __init__(self, root: Path, scripts: NodeSkillScripts) -> None:
        self.output = root / "output"
        self.output.mkdir()
        self.handles = root / "node" / "handles.json"
        self.scripts = scripts
        self.folders = Folders([Root(OUTPUT, self.output, writable=True)], KEPT_FILES)
        self.tools: dict[str, BaseTool] = {
            tool.name: tool
            for tool in LedgerTools(
                self.folders, self.output, scripts, self.handles, Replies(root / "node" / "kept")
            ).tools()
        }
        self.files: dict[str, BaseTool] = {
            tool.name: tool for tool in main_tools_for(self.folders, self.output, scripts)
        }

    def call(self, name: str, **arguments: Any) -> str:
        reply = (self.tools.get(name) or self.files[name]).invoke(arguments)
        assert isinstance(reply, str)
        return reply

    def ledger(self) -> list[dict[str, Any]]:
        units: list[dict[str, Any]] = json.loads((self.output / LEDGER).read_text(encoding="utf-8"))
        return units

    def records(self) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = json.loads(
            (self.output / FINDINGS).read_text(encoding="utf-8")
        )
        return records

    def raw(self, name: str) -> str | None:
        path = self.output / name
        return path.read_text(encoding="utf-8") if path.exists() else None

    def table(self) -> str | None:
        return self.handles.read_text(encoding="utf-8") if self.handles.exists() else None


def spawn_stand_in() -> BaseTool:
    return StructuredTool.from_function(
        func=lambda **arguments: "", name=SPAWN_TOOL, description="spawn"
    )


def main_tools_for(
    folders: Folders, output: Path, scripts: NodeSkillScripts, bookkeeping: str | None = "muninn"
) -> list[BaseTool]:
    ledger = (
        LedgerTools(
            folders,
            output,
            scripts,
            output.parent / "handles.json",
            Replies(output.parent / "kept"),
        )
        if bookkeeping == "muninn"
        else None
    )
    return main_tools(folders, output, scripts, spawn_stand_in(), ledger)


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path, NodeSkillScripts(skill_path("security-audit")))


def numbered_refs(number: int) -> dict[str, str]:
    return {**ROUTER_REFS, "surface": f"src/router.ts#GET /items/{number}"}


def covered_fields(
    agent_id: str = "hunter-1", fingerprints: tuple[str, ...] = ()
) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "status": "candidate" if fingerprints else "covered",
        "agent_id": agent_id,
        "reviewed_paths": ["src/router.ts"],
        "local_checks": [source_check(agent_id)],
        "result_fingerprints": list(fingerprints),
    }
    return fields


def id_of(setup: Setup, refs: dict[str, str]) -> str:
    return setup.scripts.coverage_id(refs)


@needs_node
def test_add_units_makes_the_ledger_when_there_is_none_and_fills_the_empty_fields(
    setup: Setup,
) -> None:
    reply = setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])

    [unit] = setup.ledger()
    assert unit == ledger_unit(id_of(setup, ROUTER_REFS), ROUTER_REFS) | {
        "surface": f"Surface of {ROUTER_REFS['surface']}",
        "boundary": f"Boundary of {ROUTER_REFS['boundary']}",
        "subsystem": f"Subsystem {ROUTER_REFS['subsystem']}",
        "ordinary_attack_class_block": None,
        "prior_status": "none",
        "attack_class": "Access control",
    }
    assert not reply.startswith("error")
    assert "u1" in reply
    assert "1 unit" in reply


@needs_node
def test_the_ledger_that_add_units_writes_passes_the_skills_validator(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(refs) for refs in (ROUTER_REFS, ADMIN_REFS)])

    run = setup.scripts.validate_coverage_ledger(setup.output / LEDGER)

    assert run.passed, run.output
    assert "PASS: 2 coverage units valid" in run.output


@needs_node
def test_add_units_sorts_the_units_and_a_handle_stays_with_its_unit(setup: Setup) -> None:
    first = setup.call("add_units", units=[new_unit_arguments(UNUSUAL_REFS)])
    second = setup.call(
        "add_units", units=[new_unit_arguments(ROUTER_REFS), new_unit_arguments(ADMIN_REFS)]
    )

    ids = [unit["coverage_id"] for unit in setup.ledger()]
    assert ids == sorted(ids)
    assert len(ids) == 3
    assert "u1" in first
    assert "u2" in second
    assert "u3" in second
    overview = setup.call("ledger_overview")
    unusual_line = next(line for line in overview.splitlines() if "café" in line)
    assert unusual_line.startswith("u1 ")


@needs_node
def test_a_new_unit_has_the_wave_the_ledger_has_reached(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS, wave=3)])

    setup.call("add_units", units=[new_unit_arguments(ADMIN_REFS)])
    setup.call("add_units", units=[new_unit_arguments(UNUSUAL_REFS, wave=2)])

    waves = {unit["canonical_refs"]["surface"]: unit["wave"] for unit in setup.ledger()}
    assert waves[ROUTER_REFS["surface"]] == 3
    assert waves[ADMIN_REFS["surface"]] == 3
    assert waves[UNUSUAL_REFS["surface"]] == 2


@needs_node
def test_a_unit_can_start_deferred_with_its_reason(setup: Setup) -> None:
    reply = setup.call(
        "add_units",
        units=[
            new_unit_arguments(
                ROUTER_REFS, status="deferred", unresolved=["Out of the time budget"]
            )
        ],
    )

    assert not reply.startswith("error")
    [unit] = setup.ledger()
    assert unit["status"] == "deferred"
    assert unit["unresolved"] == ["Out of the time budget"]


@needs_node
def test_add_units_that_the_validator_refuses_leave_the_files_as_they_were(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])
    ledger, table = setup.raw(LEDGER), setup.table()

    reply = setup.call(
        "add_units",
        units=[
            new_unit_arguments(ADMIN_REFS),
            new_unit_arguments(UNUSUAL_REFS, starting_paths=["/etc/passwd"]),
        ],
    )

    assert reply.startswith("error:")
    assert "starting_paths" in reply
    assert "ERROR" in reply
    assert setup.raw(LEDGER) == ledger
    assert setup.table() == table


@needs_node
def test_add_units_refused_for_an_empty_ledger_leaves_no_file(setup: Setup) -> None:
    reply = setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS, status="deferred")])

    assert reply.startswith("error:")
    assert "unresolved" in reply
    assert setup.raw(LEDGER) is None
    assert setup.table() is None


@needs_node
def test_a_unit_that_is_in_the_ledger_already_is_refused(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])
    ledger = setup.raw(LEDGER)

    reply = setup.call(
        "add_units", units=[new_unit_arguments(ROUTER_REFS, surface="Another label")]
    )

    assert reply.startswith("error:")
    assert "already" in reply
    assert setup.raw(LEDGER) == ledger


@needs_node
def test_add_units_with_references_the_skill_cannot_encode_is_refused(setup: Setup) -> None:
    refs = {**ROUTER_REFS, "surface": ""}

    reply = setup.call("add_units", units=[new_unit_arguments(refs)])

    assert reply.startswith("error:")
    assert setup.raw(LEDGER) is None


@needs_node
def test_add_units_with_a_missing_field_is_refused_by_its_schema(setup: Setup) -> None:
    arguments = new_unit_arguments(ROUTER_REFS)
    del arguments["boundary"]

    with pytest.raises(ValueError, match="boundary"):
        setup.call("add_units", units=[arguments])

    assert setup.raw(LEDGER) is None


@needs_node
def test_update_unit_changes_the_given_fields_by_handle_or_by_coverage_id(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS), new_unit_arguments(ADMIN_REFS)])
    router, admin = id_of(setup, ROUTER_REFS), id_of(setup, ADMIN_REFS)
    handle = {router: "u1", admin: "u2"}

    first = setup.call("update_unit", unit=handle[router], fields=covered_fields())
    second = setup.call("update_unit", unit=admin, fields=covered_fields("hunter-2"))

    assert not first.startswith("error"), first
    assert not second.startswith("error"), second
    by_id = {unit["coverage_id"]: unit for unit in setup.ledger()}
    assert by_id[router]["status"] == "covered"
    assert by_id[router]["agent_id"] == "hunter-1"
    assert by_id[admin]["agent_id"] == "hunter-2"
    assert by_id[router]["surface"] == f"Surface of {ROUTER_REFS['surface']}"


@needs_node
def test_update_unit_refused_by_the_validator_leaves_the_ledger_as_it_was(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])
    ledger = setup.raw(LEDGER)

    reply = setup.call(
        "update_unit", unit="u1", fields={"status": "covered", "agent_id": "hunter-1"}
    )

    assert reply.startswith("error:")
    assert "reviewed_paths" in reply
    assert setup.raw(LEDGER) == ledger


@needs_node
def test_update_unit_cannot_change_the_identity_of_a_covered_unit(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])
    setup.call("update_unit", unit="u1", fields=covered_fields())
    ledger = setup.raw(LEDGER)

    refs = setup.call("update_unit", unit="u1", fields={"canonical_refs": ADMIN_REFS})
    identity = setup.call("update_unit", unit="u1", fields={"coverage_id": "x"})

    for reply in (refs, identity):
        assert reply.startswith("error:")
    assert "canonical_refs" in refs
    assert "planned" in refs
    assert "coverage_id" in identity
    assert setup.raw(LEDGER) == ledger


@needs_node
def test_update_unit_with_a_name_that_is_no_unit_is_refused(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])

    reply = setup.call("update_unit", unit="u7", fields={"unresolved": []})

    assert reply.startswith("error:")
    assert "ledger_overview" in reply


@needs_node
def test_update_unit_with_no_ledger_says_there_is_none(setup: Setup) -> None:
    reply = setup.call("update_unit", unit="u1", fields={"unresolved": []})

    assert reply.startswith("error:")
    assert "add_units" in reply
    assert setup.raw(LEDGER) is None


@needs_node
def test_update_unit_keeps_a_note_in_a_field_the_skill_does_not_name(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])

    reply = setup.call("update_unit", unit="u1", fields={"hardening": ["Cookies lack Secure"]})

    assert not reply.startswith("error"), reply
    assert setup.ledger()[0]["hardening"] == ["Cookies lack Secure"]


@needs_node
def test_reassign_unit_archives_the_evidence_and_plans_the_unit_again(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])
    setup.call("update_unit", unit="u1", fields=covered_fields())

    reply = setup.call("reassign_unit", unit="u1", reason="The hunter stopped early.")

    assert not reply.startswith("error"), reply
    [unit] = setup.ledger()
    assert unit["status"] == "planned"
    assert unit["agent_id"] is None
    assert unit["wave"] == 2
    assert unit["local_checks"] == []
    [attempt] = unit["attempts"]
    assert attempt["agent_id"] == "hunter-1"
    assert attempt["wave"] == 1
    assert attempt["reassignment_reason"] == "The hunter stopped early."
    run = setup.scripts.validate_coverage_ledger(setup.output / LEDGER)
    assert run.passed, run.output


@needs_node
def test_a_unit_that_was_reassigned_takes_a_fresh_hunter(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])
    setup.call("update_unit", unit="u1", fields=covered_fields())
    setup.call("reassign_unit", unit="u1", reason="The hunter stopped early.")
    ledger = setup.raw(LEDGER)

    again = setup.call("update_unit", unit="u1", fields=covered_fields("hunter-1"))

    assert again.startswith("error:")
    assert "fresh" in again
    assert setup.raw(LEDGER) == ledger
    fresh = setup.call("update_unit", unit="u1", fields=covered_fields("hunter-2"))
    assert not fresh.startswith("error"), fresh


@needs_node
def test_a_unit_with_no_result_cannot_be_reassigned(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])
    ledger = setup.raw(LEDGER)

    reply = setup.call("reassign_unit", unit="u1", reason="Why not.")

    assert reply.startswith("error:")
    assert "covered, candidate or blocked" in reply
    assert setup.raw(LEDGER) == ledger


@needs_node
def test_reassign_unit_without_a_reason_is_refused_and_changes_nothing(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])
    setup.call("update_unit", unit="u1", fields=covered_fields())
    ledger = setup.raw(LEDGER)

    reply = setup.call("reassign_unit", unit="u1", reason="  ")

    assert reply.startswith("error:")
    assert setup.raw(LEDGER) == ledger


def with_candidates(setup: Setup, fingerprints: tuple[str, ...]) -> None:
    refs = [ROUTER_REFS, ADMIN_REFS, UNUSUAL_REFS]
    setup.call("add_units", units=[new_unit_arguments(item) for item in refs[: len(fingerprints)]])
    for number, fingerprint in enumerate(fingerprints, 1):
        setup.call(
            "update_unit",
            unit=f"u{number}",
            fields=covered_fields(f"hunter-{number}", (fingerprint,)),
        )


@needs_node
def test_put_record_makes_the_findings_and_keeps_them_in_fingerprint_order(setup: Setup) -> None:
    with_candidates(setup, ("src-handler-missing-check", "src-parser-size-hypothesis"))

    first = setup.call("put_record", record=needs_validation_record("src-parser-size-hypothesis"))
    second = setup.call("put_record", record=rejected_record("src-handler-missing-check"))

    assert not first.startswith("error"), first
    assert not second.startswith("error"), second
    assert [record["fingerprint"] for record in setup.records()] == [
        "src-handler-missing-check",
        "src-parser-size-hypothesis",
    ]
    run = setup.scripts.validate_findings(setup.output / FINDINGS)
    assert run.passed, run.output


@needs_node
def test_put_record_replaces_the_record_with_the_same_fingerprint(setup: Setup) -> None:
    with_candidates(setup, ("src-handler-missing-check",))
    setup.call("put_record", record=needs_validation_record("src-handler-missing-check"))

    reply = setup.call("put_record", record=rejected_record("src-handler-missing-check"))

    assert not reply.startswith("error"), reply
    [record] = setup.records()
    assert record["verdict"] == "rejected"


@needs_node
def test_put_record_refuses_a_confirmed_record(setup: Setup) -> None:
    with_candidates(setup, ("src-handler-missing-check",))
    record = {**needs_validation_record("src-handler-missing-check"), "verdict": "confirmed"}

    reply = setup.call("put_record", record=record)

    assert reply.startswith("error:")
    assert "confirmed" in reply
    assert setup.raw(FINDINGS) is None


@needs_node
def test_put_record_refuses_a_fingerprint_that_no_unit_lists(setup: Setup) -> None:
    with_candidates(setup, ("src-handler-missing-check",))

    reply = setup.call("put_record", record=needs_validation_record("src-parser-size-hypothesis"))

    assert reply.startswith("error:")
    assert "src-parser-size-hypothesis" in reply
    assert setup.raw(FINDINGS) is None


@needs_node
def test_put_record_accepts_a_fingerprint_that_only_an_archived_attempt_lists(
    setup: Setup,
) -> None:
    with_candidates(setup, ("src-handler-missing-check",))
    setup.call("reassign_unit", unit="u1", reason="Look again.")

    reply = setup.call("put_record", record=needs_validation_record("src-handler-missing-check"))

    assert not reply.startswith("error"), reply


@needs_node
def test_put_record_refuses_a_record_the_findings_validator_refuses(setup: Setup) -> None:
    with_candidates(setup, ("src-handler-missing-check", "src-parser-size-hypothesis"))
    setup.call("put_record", record=needs_validation_record("src-handler-missing-check"))
    findings = setup.raw(FINDINGS)
    record = needs_validation_record("src-parser-size-hypothesis")
    del record["claimed_root_cause"]

    reply = setup.call("put_record", record=record)

    assert reply.startswith("error:")
    assert "claimed_root_cause" in reply
    assert setup.raw(FINDINGS) == findings


@needs_node
def test_remove_record_deletes_one_record_and_may_leave_none(setup: Setup) -> None:
    with_candidates(setup, ("src-handler-missing-check", "src-parser-size-hypothesis"))
    setup.call("put_record", record=needs_validation_record("src-handler-missing-check"))
    setup.call("put_record", record=needs_validation_record("src-parser-size-hypothesis"))

    first = setup.call("remove_record", fingerprint="src-handler-missing-check")
    second = setup.call("remove_record", fingerprint="src-parser-size-hypothesis")

    assert not first.startswith("error"), first
    assert not second.startswith("error"), second
    assert setup.records() == []
    run = setup.scripts.validate_findings(setup.output / FINDINGS)
    assert run.passed, run.output


@needs_node
def test_remove_record_for_a_fingerprint_that_is_not_there_is_refused(setup: Setup) -> None:
    with_candidates(setup, ("src-handler-missing-check",))
    setup.call("put_record", record=needs_validation_record("src-handler-missing-check"))
    findings = setup.raw(FINDINGS)

    reply = setup.call("remove_record", fingerprint="src-other")

    assert reply.startswith("error:")
    assert "src-other" in reply
    assert setup.raw(FINDINGS) == findings


@needs_node
def test_a_change_of_a_unit_that_would_leave_a_record_without_a_unit_is_refused(
    setup: Setup,
) -> None:
    with_candidates(setup, ("src-handler-missing-check",))
    setup.call("put_record", record=needs_validation_record("src-handler-missing-check"))
    ledger = setup.raw(LEDGER)
    planned: dict[str, Any] = {
        "status": "planned",
        "agent_id": None,
        "reviewed_paths": [],
        "local_checks": [],
        "result_fingerprints": [],
    }

    reply = setup.call("update_unit", unit="u1", fields=planned)

    assert reply.startswith("error:")
    assert "src-handler-missing-check" in reply
    assert "remove_record" in reply
    assert setup.raw(LEDGER) == ledger
    setup.call("remove_record", fingerprint="src-handler-missing-check")
    assert not setup.call("update_unit", unit="u1", fields=planned).startswith("error")


@needs_node
def test_the_overview_lists_each_unit_and_record_with_its_handle(setup: Setup) -> None:
    with_candidates(setup, ("src-handler-missing-check", "src-parser-size-hypothesis"))
    setup.call("put_record", record=needs_validation_record("src-handler-missing-check"))

    lines = setup.call("ledger_overview").splitlines()

    unit_lines = [line for line in lines if line.startswith("u")]
    assert [line.split()[0] for line in unit_lines] == ["u1", "u2"]
    assert "candidate hunter-1" in unit_lines[0]
    assert "src-handler-missing-check" in unit_lines[0]
    [record_line] = [line for line in lines if line.startswith("src-handler-missing-check ")]
    assert "needs_validation" in record_line


def test_the_overview_with_no_ledger_says_how_to_make_one(setup: Setup) -> None:
    reply = setup.call("ledger_overview")

    assert not reply.startswith("error")
    assert "add_units" in reply


@needs_node
def test_handles_are_kept_in_the_node_folder_and_not_in_the_output(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS), new_unit_arguments(ADMIN_REFS)])

    table = json.loads(setup.table() or "")
    assert sorted(table["units"]) == sorted([id_of(setup, ROUTER_REFS), id_of(setup, ADMIN_REFS)])
    assert sorted(path.name for path in setup.output.iterdir()) == [LEDGER]
    assert "u1" not in (setup.raw(LEDGER) or "")


@needs_node
def test_a_new_tool_set_on_the_same_handle_file_keeps_the_handles(
    setup: Setup, tmp_path: Path
) -> None:
    setup.call("add_units", units=[new_unit_arguments(UNUSUAL_REFS)])
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])
    again = {
        tool.name: tool
        for tool in LedgerTools(
            setup.folders, setup.output, setup.scripts, setup.handles, Replies(tmp_path / "kept")
        ).tools()
    }

    reply = again["update_unit"].invoke({"unit": "u2", "fields": {"hardening": ["x"]}})

    assert not reply.startswith("error"), reply
    by_id = {unit["coverage_id"]: unit for unit in setup.ledger()}
    assert by_id[id_of(setup, ROUTER_REFS)]["hardening"] == ["x"]


@needs_node
def test_units_of_a_ledger_that_has_no_handles_get_them_on_first_use(setup: Setup) -> None:
    units = [ledger_unit(id_of(setup, refs), refs) for refs in (ADMIN_REFS, ROUTER_REFS)]
    units.sort(key=lambda unit: unit["coverage_id"])
    (setup.output / LEDGER).write_text(json.dumps(units), encoding="utf-8")

    overview = setup.call("ledger_overview")
    added = setup.call("add_units", units=[new_unit_arguments(UNUSUAL_REFS)])

    assert [line.split()[0] for line in overview.splitlines() if line.startswith("u")] == [
        "u1",
        "u2",
    ]
    assert "u3" in added


@needs_node
def test_calls_that_run_at_the_same_time_all_land_in_the_ledger(setup: Setup) -> None:
    barrier = threading.Barrier(8)

    def add(number: int) -> str:
        barrier.wait()
        return setup.call("add_units", units=[new_unit_arguments(numbered_refs(number))])

    with ThreadPoolExecutor(8) as pool:
        replies = list(pool.map(add, range(8)))

    assert not [reply for reply in replies if reply.startswith("error")], replies
    assert len(setup.ledger()) == 8
    table = json.loads(setup.table() or "")
    assert len(table["units"]) == len(set(table["units"])) == 8
    run = setup.scripts.validate_coverage_ledger(setup.output / LEDGER)
    assert run.passed, run.output


@needs_node
def test_a_validator_that_cannot_run_ends_the_node_and_changes_nothing(tmp_path: Path) -> None:
    class Stopped(NodeSkillScripts):
        def validate_coverage_ledger(self, path: Path) -> ScriptRun:
            return ScriptRun(exit_code=NOT_RUN, output="node is gone")

    stopped = Setup(tmp_path, Stopped(skill_path("security-audit")))

    with pytest.raises(ToolUnavailableError, match="node is gone"):
        stopped.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])

    assert stopped.raw(LEDGER) is None
    assert stopped.table() is None


@pytest.mark.parametrize("name", [LEDGER, FINDINGS])
@pytest.mark.parametrize(
    "path",
    [
        "/output/{name}",
        "/output//{name}",
        "/output/./{name}",
        "/output/{upper}",
    ],
)
def test_write_file_and_edit_file_refuse_the_two_files_and_name_the_tools(
    setup: Setup, name: str, path: str
) -> None:
    (setup.output / name).write_text("[]", encoding="utf-8")
    shown = path.format(name=name, upper=name.title())

    written = setup.call("write_file", path=shown, content="[1]")
    edited = setup.call("edit_file", path=shown, old_string="[]", new_string="[1]")

    for reply in (written, edited):
        assert reply.startswith("error:")
        assert "add_units" in reply
        assert "put_record" in reply
        assert "ledger_overview" in reply
    assert setup.raw(name) == "[]"


def test_write_file_and_edit_file_still_write_the_other_files_of_the_output(setup: Setup) -> None:
    wrote = setup.call("write_file", path="/output/REPORT.md", content="# one\n")
    edited = setup.call("edit_file", path="/output/REPORT.md", old_string="one", new_string="two")
    other = setup.call("write_file", path="/output/notes/coverage-ledger.json", content="{}")

    assert not wrote.startswith("error")
    assert not edited.startswith("error")
    assert not other.startswith("error")
    assert setup.raw("REPORT.md") == "# two\n"


@needs_node
def test_the_two_files_can_still_be_read_by_the_agent(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])

    read = setup.call("read_file", path="/output/coverage-ledger.json")

    assert "canonical_refs" in read


@needs_node
def test_a_folder_without_refused_files_writes_them_as_before(tmp_path: Path) -> None:
    folders = Folders([Root(OUTPUT, tmp_path, writable=True)])

    assert folders.write_file("/output/findings.json", "[]").startswith("wrote")
    assert folders.edit_file("/output/findings.json", "[]", "[1]") == "edited /output/findings.json"


def names(tools: list[BaseTool]) -> list[str]:
    return [tool.name for tool in tools]


def build(tmp_path: Path, bookkeeping: str | None) -> list[BaseTool]:
    output = tmp_path / "output"
    output.mkdir(exist_ok=True)
    folders = Folders(
        [
            Root("/target", output, writable=False),
            Root("/skills/security-audit", output, writable=False),
            Root(OUTPUT, output, writable=True),
        ]
    )
    return main_tools_for(
        folders, output, NodeSkillScripts(skill_path("security-audit")), bookkeeping
    )


@pytest.mark.parametrize("bookkeeping", [None, "agent"])
def test_with_agent_bookkeeping_the_main_agent_has_the_tools_it_has_always_had(
    tmp_path: Path, bookkeeping: str | None
) -> None:
    tools = build(tmp_path, bookkeeping)

    assert names(tools) == [*TOOLS_OF_AGENT_BOOKKEEPING, SPAWN_TOOL]
    assert {tool.name: tool.description for tool in tools if tool.name != SPAWN_TOOL} == (
        TOOLS_OF_AGENT_BOOKKEEPING
    )


def test_with_muninn_bookkeeping_the_agent_has_the_ledger_tools_and_no_sort(
    tmp_path: Path,
) -> None:
    tools = build(tmp_path, "muninn")

    assert "sort_coverage_ledger" not in names(tools)
    assert names(tools) == [
        "list_files",
        "read_file",
        "grep",
        "write_file",
        "edit_file",
        "validate_coverage_ledger",
        "validate_findings",
        "coverage_id",
        *LEDGER_TOOLS,
        SPAWN_TOOL,
    ]
    described = {tool.name: tool.description for tool in tools}
    for name in ("validate_coverage_ledger", "validate_findings", "coverage_id", "read_file"):
        assert described[name] == TOOLS_OF_AGENT_BOOKKEEPING[name]
    assert all(described[name] for name in LEDGER_TOOLS)


def test_the_arguments_of_each_ledger_tool_are_few_and_flat(tmp_path: Path) -> None:
    tools = {tool.name: tool for tool in build(tmp_path, "muninn")}

    arguments = {name: sorted(tools[name].args) for name in LEDGER_TOOLS}

    assert arguments == {
        "ledger_overview": [],
        "add_units": ["units"],
        "apply_reply": ["agent_id"],
        "update_unit": ["fields", "unit"],
        "reassign_unit": ["reason", "unit"],
        "put_record": ["record"],
        "remove_record": ["fingerprint"],
    }


def test_an_unreadable_ledger_is_refused_not_overwritten(setup: Setup) -> None:
    (setup.output / LEDGER).write_text("not json", encoding="utf-8")

    reply = setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])

    assert reply.startswith("error:")
    assert setup.raw(LEDGER) == "not json"


@needs_node
@pytest.mark.parametrize(
    "path",
    [
        "/output/coverage-ledger.json/x",
        "/output/findings.json/a/b.json",
        "/output/./coverage-ledger.json/x",
        "/output/Coverage-Ledger.json/x",
    ],
)
def test_a_path_beneath_a_kept_file_is_refused_and_the_tools_still_work(
    setup: Setup, path: str
) -> None:
    written = setup.call("write_file", path=path, content="x")
    edited = setup.call("edit_file", path=path, old_string="a", new_string="b")

    for reply in (written, edited):
        assert reply.startswith("error:")
        assert "add_units" in reply
    assert not (setup.output / LEDGER).exists()
    assert not (setup.output / FINDINGS).exists()
    assert not (setup.output / "Coverage-Ledger.json").exists()
    added = setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])
    assert not added.startswith("error"), added


@needs_node
def test_update_unit_cannot_rewrite_the_archived_attempts(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])
    setup.call("update_unit", unit="u1", fields=covered_fields())
    setup.call("reassign_unit", unit="u1", reason="The hunter stopped early.")
    ledger = setup.raw(LEDGER)

    for attempts in ([], [{"wave": 1}]):
        reply = setup.call("update_unit", unit="u1", fields={"attempts": attempts})

        assert reply.startswith("error:")
        assert "attempts" in reply
        assert "reassign_unit" in reply
        assert setup.raw(LEDGER) == ledger


@needs_node
@pytest.mark.parametrize("status", ["planned", "deferred"])
def test_update_unit_corrects_the_references_of_a_unit_with_no_evidence(
    setup: Setup, status: str
) -> None:
    extra = {"status": "deferred", "unresolved": ["Later"]} if status == "deferred" else {}
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS, **extra)])
    setup.call("add_units", units=[new_unit_arguments(UNUSUAL_REFS)])
    surface = f"Surface of {ROUTER_REFS['surface']}"

    reply = setup.call("update_unit", unit="u1", fields={"canonical_refs": ADMIN_REFS})

    assert not reply.startswith("error"), reply
    by_id = {unit["coverage_id"]: unit for unit in setup.ledger()}
    assert sorted(by_id) == sorted([id_of(setup, ADMIN_REFS), id_of(setup, UNUSUAL_REFS)])
    corrected = by_id[id_of(setup, ADMIN_REFS)]
    assert corrected["canonical_refs"] == ADMIN_REFS
    assert corrected["surface"] == surface
    assert json.loads(setup.table() or "{}")["units"][0] == id_of(setup, ADMIN_REFS)
    assert "u1" in setup.call("ledger_overview")
    again = setup.call("update_unit", unit="u1", fields={**covered_fields(), "unresolved": []})
    assert not again.startswith("error"), again
    run = setup.scripts.validate_coverage_ledger(setup.output / LEDGER)
    assert run.passed, run.output


@needs_node
def test_update_unit_refuses_to_change_the_references_of_a_unit_with_a_result(
    setup: Setup,
) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])
    setup.call("update_unit", unit="u1", fields=covered_fields())
    setup.call("reassign_unit", unit="u1", reason="The hunter stopped early.")
    ledger = setup.raw(LEDGER)

    reply = setup.call("update_unit", unit="u1", fields={"canonical_refs": ADMIN_REFS})

    assert reply.startswith("error:")
    assert "attempts" in reply
    assert setup.raw(LEDGER) == ledger


@needs_node
def test_update_unit_refuses_references_that_name_another_unit(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS), new_unit_arguments(ADMIN_REFS)])
    ledger, table = setup.raw(LEDGER), setup.table()

    reply = setup.call("update_unit", unit="u1", fields={"canonical_refs": ADMIN_REFS})

    assert reply.startswith("error:")
    assert "already in the ledger" in reply
    assert setup.raw(LEDGER) == ledger
    assert setup.table() == table


@needs_node
def test_update_unit_refuses_references_that_are_not_four_strings(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])
    ledger = setup.raw(LEDGER)

    reply = setup.call("update_unit", unit="u1", fields={"canonical_refs": {"surface": "x"}})

    assert reply.startswith("error:")
    assert setup.raw(LEDGER) == ledger


@needs_node
def test_a_wave_of_zero_is_given_to_the_validator_and_refused(setup: Setup) -> None:
    reply = setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS, wave=0)])

    assert reply.startswith("error:")
    assert "wave" in reply
    assert setup.raw(LEDGER) is None


@needs_node
def test_a_stored_wave_of_two_point_zero_counts_as_two(setup: Setup) -> None:
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])
    setup.call("update_unit", unit="u1", fields={"wave": 2.0})

    reply = setup.call("add_units", units=[new_unit_arguments(ADMIN_REFS)])

    assert not reply.startswith("error"), reply
    waves = {unit["canonical_refs"]["surface"]: unit["wave"] for unit in setup.ledger()}
    assert waves[ADMIN_REFS["surface"]] == 2


def ledger_of(setup: Setup) -> LedgerTools:
    return LedgerTools(
        setup.folders,
        setup.output,
        setup.scripts,
        setup.handles,
        Replies(setup.output.parent / "node" / "kept"),
    )


def hunters_called(first: int) -> Callable[[int], list[str]]:
    def pick(number: int) -> list[str]:
        return [f"hunter-{first + n}" for n in range(number)]

    return pick


@needs_node
def test_give_planned_with_no_planned_unit_picks_nothing_and_makes_no_file(setup: Setup) -> None:
    picked: list[int] = []

    def pick(number: int) -> list[str]:
        picked.append(number)
        return []

    assert ledger_of(setup).give_planned(pick) == []

    assert picked == []
    assert setup.raw(LEDGER) is None
    assert setup.table() is None


@needs_node
def test_give_planned_gives_every_planned_unit_in_the_order_of_the_handles_with_one_change(
    setup: Setup,
) -> None:
    ledger = ledger_of(setup)
    setup.call(
        "add_units",
        units=[
            new_unit_arguments(ROUTER_REFS),
            new_unit_arguments(ADMIN_REFS, status="deferred", unresolved=["Out of scope."]),
            new_unit_arguments(UNUSUAL_REFS),
        ],
    )
    asked: list[int] = []

    def pick(number: int) -> list[str]:
        asked.append(number)
        return hunters_called(1)(number)

    given = ledger.give_planned(pick)

    assert asked == [2]
    assert [(item.unit.handle, item.agent_id) for item in given] == [
        ("u1", "hunter-1"),
        ("u3", "hunter-2"),
    ]
    by_id = {unit["coverage_id"]: unit for unit in setup.ledger()}
    for item in given:
        saved = by_id[item.unit.coverage_id]
        assert (saved["status"], saved["agent_id"]) == ("in_progress", item.agent_id)
        assert item.unit.unit == saved
    assert by_id[id_of(setup, ADMIN_REFS)]["status"] == "deferred"


@needs_node
def test_a_unit_given_to_a_hunter_cannot_be_updated_until_the_hunter_has_returned(
    setup: Setup,
) -> None:
    ledger = ledger_of(setup)
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS)])
    ledger.give_planned(hunters_called(1))

    with pytest.raises(ValueError, match="u1 was not changed: it is with hunter-1"):
        ledger.update_unit("u1", {"starting_paths": ["src/other.ts"]})
    ledger.returned(["hunter-2"])
    with pytest.raises(ValueError, match="it is with hunter-1"):
        ledger.update_unit("u1", {"starting_paths": ["src/other.ts"]})
    ledger.returned(["hunter-1"])

    assert ledger.update_unit("u1", {"starting_paths": ["src/other.ts"]}).startswith("updated u1")


@needs_node
def test_a_change_the_validator_refuses_gives_no_unit_and_holds_no_unit(setup: Setup) -> None:
    ledger = ledger_of(setup)
    setup.call("add_units", units=[new_unit_arguments(ROUTER_REFS), new_unit_arguments(ADMIN_REFS)])
    before = setup.raw(LEDGER)

    with pytest.raises(ValueError, match="does not pass the skill's validator"):
        ledger.give_planned(lambda number: ["Hunter 1"] * number)

    assert setup.raw(LEDGER) == before
    assert ledger.update_unit("u1", {"starting_paths": ["src/other.ts"]}).startswith("updated u1")
    with pytest.raises(ValueError, match="keeps no reply of 'hunter-1'"):
        ledger.apply_reply("hunter-1")


@needs_node
def test_release_all_plans_again_the_units_still_in_progress_for_their_hunters_in_one_change(
    setup: Setup,
) -> None:
    ledger = ledger_of(setup)
    setup.call(
        "add_units",
        units=[
            new_unit_arguments(ROUTER_REFS),
            new_unit_arguments(ADMIN_REFS),
            new_unit_arguments(UNUSUAL_REFS),
        ],
    )
    first, second, third = ledger.give_planned(hunters_called(1))
    owners = {
        first.unit.coverage_id: first.agent_id,
        second.unit.coverage_id: "hunter-9",
        third.unit.coverage_id: third.agent_id,
    }

    released = ledger.release_all(owners)

    assert sorted(released) == ["u1", "u3"]
    by_id = {unit["coverage_id"]: unit for unit in setup.ledger()}
    assert [by_id[item.unit.coverage_id]["status"] for item in (first, second, third)] == [
        "planned",
        "in_progress",
        "planned",
    ]
    assert by_id[first.unit.coverage_id]["agent_id"] is None
