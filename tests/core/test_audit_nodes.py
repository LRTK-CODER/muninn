import json
import shutil
from pathlib import Path

import pytest

from muninn.core import skills
from muninn.core.errors import FlowLoadError
from muninn.core.flow import (
    BUNDLED_FLOWS,
    AuditNode,
    Flow,
    ModelSpec,
    bundled_flow_names,
    flow_differences,
    flow_digest,
    flow_text,
    load_flow,
    rerun_flow,
    resolve_flow,
)
from muninn.core.results import AuditOutput
from muninn.core.skills import skill_digest, skill_path

TASK = "Run a full audit of /target.\n"

FLOW = """\
name: audit
model: codex:gpt-6-luna
nodes:
  - id: audit
    kind: audit
    model: codex:gpt-6-luna
    skill: security-audit
    task: task.md
"""


def write_flow(directory: Path, text: str = FLOW) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "task.md").write_text(TASK, encoding="utf-8")
    path = directory / "flow.yaml"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def copied_skills(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "skills"
    shutil.copytree(skill_path("security-audit"), folder / "security-audit")
    monkeypatch.setattr(skills, "BUNDLED_SKILLS", folder)
    return folder / "security-audit"


def test_an_audit_node_loads_with_the_task_text_and_the_skill_digest(tmp_path: Path) -> None:
    flow = load_flow(write_flow(tmp_path / "flow"))

    [node] = flow.nodes
    assert isinstance(node, AuditNode)
    assert node.task == TASK
    assert node.model == ModelSpec(provider="codex", name="gpt-6-luna")
    assert (node.skill.name, node.skill.digest) == (
        "security-audit",
        skill_digest(skill_path("security-audit")),
    )
    assert (node.max_subagents, node.result_name, node.passes) == (4, AuditOutput.name, 1)
    assert flow.model_for(node) == node.model


def test_the_stored_flow_holds_the_model_as_text_and_the_skill_digest(tmp_path: Path) -> None:
    flow = load_flow(write_flow(tmp_path / "flow"))

    stored = json.loads(flow_text(flow))["nodes"][0]

    assert stored == {
        "id": "audit",
        "kind": "audit",
        "model": "codex:gpt-6-luna",
        "skill": {"name": "security-audit", "digest": skill_digest(skill_path("security-audit"))},
        "task": TASK,
        "max_subagents": 4,
    }
    assert Flow.model_validate_json(flow_text(flow)) == flow


def test_a_changed_copy_of_the_skill_gives_another_flow_digest(
    tmp_path: Path, copied_skills: Path
) -> None:
    path = write_flow(tmp_path / "flow")
    before = flow_digest(load_flow(path))

    with (copied_skills / "SKILL.md").open("a", encoding="utf-8") as handle:
        handle.write("\n")

    assert flow_digest(load_flow(path)) != before


def test_an_unchanged_copy_of_the_skill_gives_the_same_digest(
    tmp_path: Path, copied_skills: Path
) -> None:
    bundled = Path(skills.__file__).resolve().parents[1] / "skills" / "security-audit"

    [node] = load_flow(write_flow(tmp_path / "flow")).nodes

    assert isinstance(node, AuditNode)
    assert node.skill.digest == skill_digest(bundled)


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("skill: no-such-skill", "no bundled skill named 'no-such-skill'"),
        ("skill: ../skills", "no bundled skill named '../skills'"),
        ("skill: [security-audit]", "must be the name of a skill"),
        ("task: missing.md", "cannot read"),
        ("model: gpt-6-luna", "must look like provider:model"),
        ("model: 3", "must look like provider:model"),
    ],
)
def test_a_bad_audit_node_is_a_load_error(tmp_path: Path, line: str, message: str) -> None:
    key = line.split(":")[0]
    text = "\n".join(
        f"    {line}" if row.startswith(f"    {key}:") else row for row in FLOW.splitlines()
    )

    with pytest.raises(FlowLoadError, match=r"nodes\.0") as refused:
        load_flow(write_flow(tmp_path / "flow", text))

    assert message in str(refused.value)


@pytest.mark.parametrize("limit", [0, 17, "4"])
def test_the_number_of_sub_agents_at_once_is_from_1_to_16(tmp_path: Path, limit: object) -> None:
    text = FLOW + f"    max_subagents: {json.dumps(limit)}\n"

    with pytest.raises(FlowLoadError, match=r"nodes\.0\.max_subagents"):
        load_flow(write_flow(tmp_path / "flow", text))


def test_an_audit_node_cannot_carry_the_keys_of_an_agent_node(tmp_path: Path) -> None:
    with pytest.raises(FlowLoadError, match=r"nodes\.0\.prompt"):
        load_flow(write_flow(tmp_path / "flow", FLOW + "    prompt: task.md\n"))


def test_an_audit_node_cannot_be_repeated(tmp_path: Path) -> None:
    with pytest.raises(FlowLoadError, match="has none"):
        load_flow(write_flow(tmp_path / "flow"), repeat=2)


def test_flow_differences_name_the_changed_model_task_and_skill(tmp_path: Path) -> None:
    old = load_flow(write_flow(tmp_path / "flow"))
    [node] = old.nodes
    assert isinstance(node, AuditNode)
    changed = node.model_copy(
        update={
            "model": ModelSpec.parse("openai:gpt-6-luna"),
            "task": "Another task.",
            "skill": node.skill.model_copy(update={"digest": "0" * 64}),
            "max_subagents": 2,
        }
    )

    differences = flow_differences(old, old.model_copy(update={"nodes": [changed]}))

    assert sorted(differences) == [
        "audit: max_subagents 4 -> 2",
        "audit: model codex:gpt-6-luna -> openai:gpt-6-luna",
        "audit: skill security-audit changed",
        "audit: task changed",
    ]


def test_a_rerun_flow_keeps_an_audit_node_as_it_ran(tmp_path: Path) -> None:
    saved = load_flow(write_flow(tmp_path / "flow"))
    now = saved.model_copy(update={"model": "openai:other"})

    assert rerun_flow(saved, now, 1).nodes == saved.nodes


def test_the_bundled_audit_flow_has_one_audit_node_with_the_bundled_skill_and_its_task() -> None:
    flow = load_flow(resolve_flow("audit"))

    [node] = flow.nodes
    assert isinstance(node, AuditNode)
    assert (flow.name, node.id, str(node.model)) == ("audit", "audit", "codex:gpt-6-luna")
    assert node.skill.name == "security-audit"
    assert node.skill.digest == skill_digest(skill_path("security-audit"))
    assert node.task == (BUNDLED_FLOWS / "audit" / "task.md").read_text(encoding="utf-8")
    assert "validate_coverage_ledger" in node.task
    assert node.max_subagents == 8
    assert node.hunting_minutes == 10


def test_an_audit_node_has_no_critic_rounds_unless_the_flow_gives_them(tmp_path: Path) -> None:
    [node] = load_flow(write_flow(tmp_path / "flow")).nodes

    assert isinstance(node, AuditNode)
    assert node.critic_rounds == 0


def test_the_critic_rounds_of_a_node_are_part_of_the_stored_flow_and_its_digest(
    tmp_path: Path,
) -> None:
    plain = load_flow(write_flow(tmp_path / "plain"))
    rounds = load_flow(write_flow(tmp_path / "rounds", FLOW + "    critic_rounds: 2\n"))

    assert "critic_rounds" not in json.loads(flow_text(plain))["nodes"][0]
    assert json.loads(flow_text(rounds))["nodes"][0]["critic_rounds"] == 2
    assert Flow.model_validate_json(flow_text(rounds)) == rounds
    assert flow_digest(rounds) != flow_digest(plain)
    assert flow_differences(plain, rounds) == ["audit: critic_rounds 0 -> 2"]


@pytest.mark.parametrize("rounds", [6, -1, "2", 1.5])
def test_the_critic_rounds_are_a_whole_number_from_0_to_5(tmp_path: Path, rounds: object) -> None:
    text = FLOW + f"    critic_rounds: {json.dumps(rounds)}\n"

    with pytest.raises(FlowLoadError, match=r"nodes\.0\.critic_rounds"):
        load_flow(write_flow(tmp_path / "flow", text))


@pytest.mark.parametrize("rounds", [0, 5])
def test_the_ends_of_the_critic_rounds_load(tmp_path: Path, rounds: int) -> None:
    [node] = load_flow(write_flow(tmp_path / "flow", FLOW + f"    critic_rounds: {rounds}\n")).nodes

    assert isinstance(node, AuditNode)
    assert node.critic_rounds == rounds


def test_an_audit_node_keeps_its_bookkeeping_unless_the_flow_says_muninn(tmp_path: Path) -> None:
    [node] = load_flow(write_flow(tmp_path / "flow")).nodes

    assert isinstance(node, AuditNode)
    assert node.bookkeeping == "agent"


def test_the_muninn_bookkeeping_changes_the_stored_flow_and_its_digest(tmp_path: Path) -> None:
    plain = load_flow(write_flow(tmp_path / "plain"))
    kept = load_flow(write_flow(tmp_path / "kept", FLOW + "    bookkeeping: muninn\n"))
    said = load_flow(write_flow(tmp_path / "said", FLOW + "    bookkeeping: agent\n"))

    assert "bookkeeping" not in json.loads(flow_text(plain))["nodes"][0]
    assert json.loads(flow_text(kept))["nodes"][0]["bookkeeping"] == "muninn"
    assert Flow.model_validate_json(flow_text(kept)) == kept
    assert flow_digest(kept) != flow_digest(plain)
    assert flow_differences(plain, kept) == ["audit: bookkeeping agent -> muninn"]
    assert flow_digest(said) == flow_digest(plain)


@pytest.mark.parametrize("value", ["muninn2", "", "Muninn", 1, True, None])
def test_the_bookkeeping_is_agent_or_muninn(tmp_path: Path, value: object) -> None:
    text = FLOW + f"    bookkeeping: {json.dumps(value)}\n"

    with pytest.raises(FlowLoadError, match=r"nodes\.0\.bookkeeping"):
        load_flow(write_flow(tmp_path / "flow", text))


def test_only_the_bundled_audit_flow_asks_for_muninn_bookkeeping() -> None:
    asked = {
        name
        for name in bundled_flow_names()
        for node in load_flow(resolve_flow(name)).nodes
        if getattr(node, "bookkeeping", "agent") == "muninn"
    }

    assert asked == {"audit"}


def test_the_bundled_audit_flow_sends_the_final_critic_s_gaps_back_once_at_most() -> None:
    [node] = load_flow(resolve_flow("audit")).nodes

    assert isinstance(node, AuditNode)
    assert node.critic_rounds == 1


def saved_output(**extra: object) -> dict[str, object]:
    return {
        "schema": "audit-output/1",
        "run_status": "complete",
        "incomplete_reason": None,
        "records": {"confirmed": 0, "needs_validation": 1, "rejected": 0},
        "subagents": 3,
        "ledger": None,
        "findings": None,
        "files": ["REPORT.md"],
        **extra,
    }


def test_a_stored_audit_output_without_the_critic_field_still_loads() -> None:
    output = AuditOutput.from_json(saved_output())

    assert output.coverage_critic is None
    assert "coverage_critic" not in output.to_json()


def test_a_stored_audit_output_keeps_the_counts_of_the_critic() -> None:
    counts = {"corrections": 1, "missing_units": 2, "reassign_ids": 0}

    output = AuditOutput.from_json(saved_output(coverage_critic=counts))

    assert output.coverage_critic is not None
    assert output.coverage_critic.corrections == 1
    assert output.to_json()["coverage_critic"] == counts


def test_a_stored_audit_output_without_the_open_work_field_still_loads() -> None:
    output = AuditOutput.from_json(saved_output(coverage_critic=None))

    assert output.open_work is None
    assert "open_work" not in output.to_json()


def test_a_stored_audit_output_keeps_what_the_work_rounds_left() -> None:
    saved = {
        "rounds": 2,
        "unfinished_units": 6,
        "unrecorded_fingerprints": 10,
        "missing": ["architecture.md", "coverage units", "REPORT.md"],
        "stale_report": False,
    }

    output = AuditOutput.from_json(saved_output(open_work=saved))

    assert output.open_work is not None
    assert output.open_work.model_dump() == saved
    assert output.to_json()["open_work"] == saved
    assert AuditOutput.from_json(output.to_json()) == output


def test_an_open_work_with_no_rounds_and_nothing_open_is_kept() -> None:
    saved = {
        "rounds": 0,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": [],
        "stale_report": False,
    }

    output = AuditOutput.from_json(saved_output(open_work=saved))

    assert output.open_work is not None
    assert output.to_json()["open_work"] == saved


def test_a_stored_open_work_with_a_stale_report_round_trips() -> None:
    saved = {
        "rounds": 3,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": [],
        "stale_report": True,
    }

    output = AuditOutput.from_json(saved_output(open_work=saved))

    assert output.open_work is not None
    assert output.open_work.stale_report is True
    assert output.to_json()["open_work"] == saved
    assert AuditOutput.from_json(output.to_json()) == output


def test_an_open_work_saved_before_the_stale_report_field_still_loads_with_it_false() -> None:
    saved = {
        "rounds": 2,
        "unfinished_units": 6,
        "unrecorded_fingerprints": 10,
        "missing": ["architecture.md", "coverage units"],
    }

    output = AuditOutput.from_json(saved_output(open_work=saved))

    assert output.open_work is not None
    assert output.open_work.stale_report is False
    assert output.open_work.missing == ["architecture.md", "coverage units"]
    assert output.to_json()["open_work"] == {**saved, "stale_report": False}


def test_a_stale_report_field_that_is_not_a_boolean_makes_the_stored_output_unreadable() -> None:
    saved = {
        "rounds": 1,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": [],
        "stale_report": "yes please",
    }

    with pytest.raises(ValueError, match="open_work"):
        AuditOutput.from_json(saved_output(open_work=saved))


@pytest.mark.parametrize(
    "broken",
    [
        {"rounds": -1, "unfinished_units": 0, "unrecorded_fingerprints": 0, "missing": []},
        {"rounds": 1, "unfinished_units": -1, "unrecorded_fingerprints": 0, "missing": []},
        {"rounds": 1, "unfinished_units": 0, "unrecorded_fingerprints": -1, "missing": []},
        {"rounds": 1, "unfinished_units": 0, "unrecorded_fingerprints": 0},
        {"rounds": 1, "unfinished_units": 0, "unrecorded_fingerprints": 0, "missing": [], "x": 1},
    ],
)
def test_an_open_work_field_that_does_not_fit_makes_the_stored_output_unreadable(
    broken: dict[str, object],
) -> None:
    with pytest.raises(ValueError, match="open_work"):
        AuditOutput.from_json(saved_output(open_work=broken))
