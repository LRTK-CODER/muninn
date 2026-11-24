import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.tools import BaseTool

from audit_fixtures import (
    ALL_REFS,
    ROUTER_REFS,
    UNUSUAL_REFS,
    ledger_unit,
    needs_node,
    valid_records,
)
from muninn.adapters.node_scripts import NodeSkillScripts
from muninn.core.errors import ToolUnavailableError
from muninn.core.skills import skill_path
from muninn.flow.audit_tools import OUTPUT, AuditScriptTools
from muninn.flow.folders import Folders, Root

FINGERPRINTS = ("src-handler-missing-check", "src-parser-size-hypothesis", "src-router-auth-bypass")
LEDGER = "coverage-ledger.json"
FINDINGS = "findings.json"


class Unavailable(NodeSkillScripts):
    def sorted_ledger(self, ledger_json: str) -> str:
        raise ToolUnavailableError("Node.js stopped answering")


class Setup:
    def __init__(self, output: Path, scripts: NodeSkillScripts) -> None:
        self.output = output
        self.scripts = scripts
        folders = Folders([Root(OUTPUT, output, writable=True)])
        self.tools: dict[str, BaseTool] = {
            tool.name: tool for tool in AuditScriptTools(folders, output, scripts).tools()
        }

    def call(self, name: str, **arguments: Any) -> str:
        reply = self.tools[name].invoke(arguments)
        assert isinstance(reply, str)
        return reply

    def write(self, name: str, text: str) -> None:
        (self.output / name).write_text(text, encoding="utf-8")


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    output = tmp_path / "output"
    output.mkdir()
    return Setup(output, NodeSkillScripts(skill_path("security-audit")))


def units_in(refs_list: list[dict[str, str]], setup: Setup) -> list[dict[str, Any]]:
    return [
        ledger_unit(
            setup.call("coverage_id", canonical_refs=refs), refs, FINGERPRINTS[index : index + 1]
        )
        for index, refs in enumerate(refs_list)
    ]


def test_the_four_tools_are_named_for_the_agent(setup: Setup) -> None:
    assert list(setup.tools) == [
        "validate_coverage_ledger",
        "validate_findings",
        "coverage_id",
        "sort_coverage_ledger",
    ]


@needs_node
def test_a_ledger_with_skill_ids_passes_only_after_sort_coverage_ledger(setup: Setup) -> None:
    units = units_in(ALL_REFS, setup)
    unsorted_units = sorted(units, key=lambda unit: unit["coverage_id"], reverse=True)
    setup.write(LEDGER, json.dumps(unsorted_units))

    before = setup.call("validate_coverage_ledger")
    sorted_reply = setup.call("sort_coverage_ledger")
    after = setup.call("validate_coverage_ledger")

    assert before.startswith("exit code 1\n")
    assert "sorted lexicographically" in before
    assert sorted_reply == f"sorted 3 coverage units in {OUTPUT}/{LEDGER}"
    assert after.startswith("exit code 0\n")
    assert "PASS: 3 coverage units valid" in after
    written = json.loads((setup.output / LEDGER).read_text(encoding="utf-8"))
    assert [unit["coverage_id"] for unit in written] == sorted(
        unit["coverage_id"] for unit in units
    )


@needs_node
def test_coverage_id_returns_what_the_validator_expects(setup: Setup) -> None:
    ids = [setup.call("coverage_id", canonical_refs=refs) for refs in (UNUSUAL_REFS, ROUTER_REFS)]
    units = [
        ledger_unit(unit_id, refs)
        for unit_id, refs in sorted(zip(ids, (UNUSUAL_REFS, ROUTER_REFS), strict=True))
    ]
    setup.write(LEDGER, json.dumps(units))

    assert setup.call("validate_coverage_ledger").startswith("exit code 0\n")


@needs_node
def test_validate_findings_passes_valid_records_and_reports_a_broken_one(setup: Setup) -> None:
    records = valid_records()
    setup.write(FINDINGS, json.dumps(records))
    passed = setup.call("validate_findings")
    del records[0]["claimed_root_cause"]
    setup.write(FINDINGS, json.dumps(records))

    failed = setup.call("validate_findings")

    assert passed.startswith("exit code 0\n")
    assert failed.startswith("exit code 1\n")
    assert "claimed_root_cause" in failed


@pytest.mark.parametrize("tool", ["validate_coverage_ledger", "validate_findings"])
def test_a_validator_without_its_file_replies_with_an_error(setup: Setup, tool: str) -> None:
    reply = setup.call(tool)

    name = LEDGER if tool == "validate_coverage_ledger" else FINDINGS
    assert reply == f"error: {name} is missing from the output folder; write it there."


@pytest.mark.parametrize("tool", ["validate_coverage_ledger", "validate_findings"])
def test_a_validator_refuses_a_file_that_is_not_regular(setup: Setup, tool: str) -> None:
    name = LEDGER if tool == "validate_coverage_ledger" else FINDINGS
    (setup.output / name).mkdir()

    assert setup.call(tool).startswith(f"error: {name} in the output folder is not a regular file")


@needs_node
@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("not json", "the ledger is not valid JSON"),
        ('{"units": []}', "must be a JSON array"),
        ('[{"wave": 1}]', "string coverage_id"),
    ],
)
def test_sorting_a_malformed_ledger_replies_with_an_error_and_keeps_the_file(
    setup: Setup, text: str, message: str
) -> None:
    setup.write(LEDGER, text)

    reply = setup.call("sort_coverage_ledger")

    assert reply.startswith("error: ")
    assert message in reply
    assert (setup.output / LEDGER).read_text(encoding="utf-8") == text


@needs_node
def test_sorting_a_ledger_nested_past_the_validators_limit_keeps_the_file(setup: Setup) -> None:
    text = '[{"coverage_id": "a", "x": ' + "[" * 3000 + "]" * 3000 + "}]"
    setup.write(LEDGER, text)

    reply = setup.call("sort_coverage_ledger")

    assert reply.startswith("error: ")
    assert "nesting depth limit 64" in reply
    assert (setup.output / LEDGER).read_bytes() == text.encode("utf-8")


def test_sorting_a_missing_ledger_replies_with_an_error(setup: Setup) -> None:
    reply = setup.call("sort_coverage_ledger")

    assert reply == f"error: '{OUTPUT}/{LEDGER}' is not an existing file"
    assert not (setup.output / LEDGER).exists()


@needs_node
def test_coverage_id_with_references_the_skill_refuses_replies_with_its_message(
    setup: Setup,
) -> None:
    reply = setup.call("coverage_id", canonical_refs={"surface": "src/a.ts#GET /"})

    assert reply == "error: canonical_refs has missing or unexpected fields"


def test_a_script_that_cannot_run_is_an_exception_and_not_a_reply(
    tmp_path: Path,
) -> None:
    output = tmp_path / "output"
    output.mkdir()
    setup = Setup(output, Unavailable(skill_path("security-audit")))
    setup.write(LEDGER, "[]")

    with pytest.raises(ToolUnavailableError, match="stopped answering"):
        setup.call("sort_coverage_ledger")
    assert (output / LEDGER).read_text(encoding="utf-8") == "[]"
