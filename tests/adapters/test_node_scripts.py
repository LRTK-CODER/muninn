import json
import math
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest

from audit_fixtures import (
    ALL_REFS,
    ROUTER_REFS,
    UNUSUAL_REFS,
    ledger_unit,
    needs_node,
    valid_ledger,
    valid_records,
)
from muninn.adapters.node_scripts import _HELPER_SOURCE, NodeSkillScripts
from muninn.core.errors import ToolUnavailableError
from muninn.core.skills import skill_path

VALIDATOR_BYTE_LIMIT = 5 * 1024 * 1024
FINGERPRINTS = ("src-handler-missing-check", "src-parser-size-hypothesis", "src-router-auth-bypass")


@pytest.fixture
def scripts() -> NodeSkillScripts:
    return NodeSkillScripts(skill_path("security-audit"))


def fake_node(folder: Path, body: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    program = folder / "node"
    program.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    program.chmod(program.stat().st_mode | stat.S_IEXEC)


def write_file(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


@needs_node
def test_a_ledger_with_skill_ids_in_skill_order_passes(
    scripts: NodeSkillScripts, tmp_path: Path
) -> None:
    path = write_file(tmp_path, "ledger.json", valid_ledger(scripts, FINGERPRINTS))

    result = scripts.validate_coverage_ledger(path)

    assert result.passed, result.output
    assert "PASS: 3 coverage units valid" in result.output


@needs_node
def test_a_ledger_with_two_units_swapped_fails(scripts: NodeSkillScripts, tmp_path: Path) -> None:
    units = json.loads(valid_ledger(scripts, FINGERPRINTS))
    units[0], units[1] = units[1], units[0]
    path = write_file(tmp_path, "ledger.json", json.dumps(units))

    result = scripts.validate_coverage_ledger(path)

    assert not result.passed
    assert "sorted lexicographically" in result.output


@needs_node
def test_a_ledger_with_one_id_changed_by_one_character_fails(
    scripts: NodeSkillScripts, tmp_path: Path
) -> None:
    units = json.loads(valid_ledger(scripts, FINGERPRINTS))
    units[1]["coverage_id"] = units[1]["coverage_id"][:-1] + "x"
    path = write_file(tmp_path, "ledger.json", json.dumps(units))

    result = scripts.validate_coverage_ledger(path)

    assert not result.passed
    assert "expected canonical ID" in result.output


@needs_node
def test_a_valid_findings_file_passes_and_a_broken_record_fails(
    scripts: NodeSkillScripts, tmp_path: Path
) -> None:
    records = valid_records()
    good = write_file(tmp_path, "good.json", json.dumps(records))
    del records[0]["claimed_root_cause"]
    bad = write_file(tmp_path, "bad.json", json.dumps(records))

    assert scripts.validate_findings(good).passed
    broken = scripts.validate_findings(bad)
    assert not broken.passed
    assert "claimed_root_cause" in broken.output


@needs_node
def test_the_coverage_id_encodes_every_reference_by_the_skills_rule(
    scripts: NodeSkillScripts,
) -> None:
    assert scripts.coverage_id(UNUSUAL_REFS) == (
        "src%2Fcaf%C3%A9%2Froutes.ts%23GET%20%2Ffiles%2F%3Aname"
        "::src%2Fauthz.ts%23require%20Owner"
        "::packages%2Fapi"
        "::ATTACK-CLASSES.md%23Access%20control"
    )


@needs_node
def test_a_lifecycle_reference_is_appended(scripts: NodeSkillScripts) -> None:
    plain = scripts.coverage_id(ROUTER_REFS)

    assert scripts.coverage_id({**ROUTER_REFS, "lifecycle": "logout"}) == f"{plain}::logout"


@needs_node
@pytest.mark.parametrize(
    "refs",
    [
        {"surface": "a"},
        {**ROUTER_REFS, "extra": "x"},
        {**ROUTER_REFS, "surface": " padded "},
        {**ROUTER_REFS, "surface": ""},
    ],
)
def test_references_the_skill_does_not_accept_raise_with_its_message(
    scripts: NodeSkillScripts, refs: dict[str, str]
) -> None:
    with pytest.raises(ValueError, match="canonical"):
        scripts.coverage_id(refs)


@needs_node
def test_caller_data_is_never_run_as_code(scripts: NodeSkillScripts, tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    hostile = f"');require('fs').writeFileSync({str(marker)!r},'x');('"

    result = scripts.coverage_id({**ROUTER_REFS, "surface": hostile})

    assert not marker.exists()
    assert "%27%29%3B" in result


@needs_node
def test_sorted_ledger_orders_units_by_code_unit_comparison_not_locale(
    scripts: NodeSkillScripts,
) -> None:
    units = [{"coverage_id": name, "n": index} for index, name in enumerate(["b", "B", "a"])]

    ordered = json.loads(scripts.sorted_ledger(json.dumps(units)))

    assert [unit["coverage_id"] for unit in ordered] == ["B", "a", "b"]
    assert [unit["n"] for unit in ordered] == [1, 2, 0]


@needs_node
def test_sorted_ledger_gives_a_ledger_the_validator_accepts(
    scripts: NodeSkillScripts, tmp_path: Path
) -> None:
    units = [ledger_unit(scripts.coverage_id(refs), refs) for refs in reversed(ALL_REFS)]

    ordered = scripts.sorted_ledger(json.dumps(units))

    assert not scripts.validate_coverage_ledger(
        write_file(tmp_path, "unsorted.json", json.dumps(units))
    ).passed
    assert scripts.validate_coverage_ledger(write_file(tmp_path, "sorted.json", ordered)).passed


@needs_node
@pytest.mark.parametrize(
    "text",
    ["not json", "{}", "[1]", '[{"coverage_id": 3}]', '[{"name": "x"}]', "null"],
)
def test_sorted_ledger_refuses_text_that_is_not_a_ledger(
    scripts: NodeSkillScripts, text: str
) -> None:
    with pytest.raises(ValueError, match="ledger"):
        scripts.sorted_ledger(text)


def nested_ledger(depth: int) -> str:
    return '[{"coverage_id": "a", "x": ' + "[" * depth + "]" * depth + "}]"


@needs_node
def test_sorted_ledger_refuses_what_the_validator_refuses_for_its_structure(
    scripts: NodeSkillScripts,
) -> None:
    with pytest.raises(ValueError, match="nesting depth limit 64"):
        scripts.sorted_ledger(nested_ledger(3000))


@needs_node
def test_sorted_ledger_refuses_text_over_the_validators_byte_limit(
    scripts: NodeSkillScripts,
) -> None:
    text = '[{"coverage_id": "a", "x": "' + "y" * VALIDATOR_BYTE_LIMIT + '"}]'

    with pytest.raises(ValueError, match="byte limit"):
        scripts.sorted_ledger(text)


@needs_node
def test_sorted_ledger_refuses_a_result_over_the_byte_limit_naming_its_size(
    scripts: NodeSkillScripts,
) -> None:
    unit = '{"coverage_id": "a", "x": ' + "[" * 60 + "]" * 60 + "}"
    text = "[" + ",".join([unit] * 6000) + "]"
    assert len(text) < VALIDATOR_BYTE_LIMIT

    with pytest.raises(ValueError, match=r"would be \d+ bytes"):
        scripts.sorted_ledger(text)


@needs_node
def test_sorted_ledger_still_sorts_a_text_at_the_nesting_limit(
    scripts: NodeSkillScripts,
) -> None:
    ordered = json.loads(scripts.sorted_ledger(nested_ledger(62)))

    assert ordered[0]["coverage_id"] == "a"


@needs_node
def test_prepare_accepts_this_node(scripts: NodeSkillScripts) -> None:
    scripts.prepare()


def test_without_node_prepare_names_node_js(
    scripts: NodeSkillScripts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(ToolUnavailableError, match=r"Node\.js"):
        scripts.prepare()


def test_a_node_that_cannot_load_the_scripts_fails_prepare_naming_node_js(
    scripts: NodeSkillScripts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_node(tmp_path / "bin", "echo 'SyntaxError: Unexpected token' >&2\nexit 1")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))

    with pytest.raises(ToolUnavailableError, match=r"Node\.js.*SyntaxError"):
        scripts.prepare()


def test_prepare_fails_when_a_script_is_missing_from_the_folder(tmp_path: Path) -> None:
    with pytest.raises(ToolUnavailableError, match=r"validate-coverage-ledger\.cjs"):
        NodeSkillScripts(tmp_path).prepare()


def test_a_validator_run_without_node_returns_a_failed_run(
    scripts: NodeSkillScripts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))

    result = scripts.validate_findings(write_file(tmp_path, "findings.json", "[]"))

    assert not result.passed
    assert result.exit_code == -1
    assert "Node.js" in result.output


def test_coverage_id_without_node_raises_unavailable(
    scripts: NodeSkillScripts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(ToolUnavailableError, match=r"Node\.js"):
        scripts.coverage_id(ROUTER_REFS)


def test_a_validator_that_runs_too_long_returns_a_failed_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_node(tmp_path / "bin", "exec /bin/sleep 30")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    slow = NodeSkillScripts(skill_path("security-audit"), time_limit_seconds=0.3)

    result = slow.validate_coverage_ledger(write_file(tmp_path, "ledger.json", "[]"))

    assert not result.passed
    assert "did not finish within 0.3 seconds" in result.output


def test_a_child_process_sees_only_path(
    scripts: NodeSkillScripts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_node(tmp_path / "bin", "exec /usr/bin/env")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("MUNINN_SECRET_FOR_TEST", "hunter2")

    result = scripts.validate_findings(write_file(tmp_path, "findings.json", "[]"))

    assert "hunter2" not in result.output
    names = {line.partition("=")[0] for line in result.output.splitlines()}
    assert names - {"PWD", "SHLVL", "_", "OLDPWD"} == {"PATH"}


@needs_node
def test_the_validators_report_a_missing_file_as_a_failed_run(
    scripts: NodeSkillScripts, tmp_path: Path
) -> None:
    result = scripts.validate_findings(tmp_path / "absent.json")

    assert not result.passed
    assert "Failed to read findings JSON" in result.output


@needs_node
@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, object()])
def test_a_value_json_cannot_carry_is_a_value_error_not_an_unavailable_node(
    scripts: NodeSkillScripts, value: object
) -> None:
    with pytest.raises(ValueError, match="JSON"):
        scripts.coverage_id({**ROUTER_REFS, "surface": value})  # type: ignore[dict-item]
    broken: Any = value
    with pytest.raises(ValueError, match="JSON"):
        scripts.sorted_ledger(broken)


@pytest.mark.parametrize("value", [math.nan, object()])
def test_node_is_not_started_for_a_value_json_cannot_carry(
    scripts: NodeSkillScripts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: object
) -> None:
    marker = tmp_path / "started"
    fake_node(tmp_path / "bin", f"touch {marker}\necho '{{}}'")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))

    with pytest.raises(ValueError, match="JSON"):
        scripts.coverage_id({**ROUTER_REFS, "surface": value})  # type: ignore[dict-item]

    assert not marker.exists()


@pytest.mark.parametrize("refs", [None, 3, "surface", ["surface", "boundary"], [("surface", "a")]])
def test_coverage_id_needs_a_mapping(
    scripts: NodeSkillScripts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refs: object
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    argument: Any = refs

    with pytest.raises(ValueError, match="mapping"):
        scripts.coverage_id(argument)


@needs_node
def test_the_helper_answers_with_an_error_for_a_request_that_is_not_json() -> None:
    done = subprocess.run(  # noqa: S603
        ["node", "-e", _HELPER_SOURCE],  # noqa: S607
        input="not json",
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    assert "error" in json.loads(done.stdout)


def test_the_reason_is_the_first_stderr_line_with_error_not_the_node_banner(
    scripts: NodeSkillScripts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_node(
        tmp_path / "bin",
        "printf 'file.js:1\\nSyntaxError: Unexpected token\\n    at x\\n' >&2\n"
        "printf '\\nNode.js v18.0.0\\n' >&2\n"
        "exit 1",
    )
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))

    with pytest.raises(ToolUnavailableError) as raised:
        scripts.coverage_id(ROUTER_REFS)

    assert "SyntaxError: Unexpected token" in str(raised.value)
    assert "v18" not in str(raised.value)


def test_the_reason_falls_back_to_the_last_stderr_line(
    scripts: NodeSkillScripts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_node(tmp_path / "bin", "printf 'first\\nlast words\\n' >&2\nexit 1")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))

    with pytest.raises(ToolUnavailableError, match="last words"):
        scripts.coverage_id(ROUTER_REFS)
