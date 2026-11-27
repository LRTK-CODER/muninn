import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.tools import BaseTool

from audit_fixtures import (
    UNIT_REFS,
    candidate_verdict,
    confirmed_record,
    hunter_candidate,
    hunter_entry,
    hunter_reply,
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
from muninn.flow.folders import Folders, Root
from muninn.flow.ledger_tools import KEPT_FILES, LedgerTools
from muninn.flow.replies import Replies

OUTPUT = "/output"
LEDGER = "coverage-ledger.json"
FINDINGS = "findings.json"
FIRST = "src-handler-missing-check"
SECOND = "src-parser-size-hypothesis"
THIRD = "src-router-auth-bypass"


class Bench:
    def __init__(self, root: Path, scripts: NodeSkillScripts) -> None:
        self.output = root / "output"
        self.output.mkdir()
        self.scripts = scripts
        self.replies = Replies(root / "node" / "bookkeeping")
        self.replies.start()
        self.folders = Folders(
            [
                Root(OUTPUT, self.output, writable=True),
                Root("/replies", self.replies.folder, writable=False),
            ],
            KEPT_FILES,
        )
        self.ledger_tools = LedgerTools(
            self.folders, self.output, scripts, root / "node" / "handles.json", self.replies
        )
        self.tools: dict[str, BaseTool] = {tool.name: tool for tool in self.ledger_tools.tools()}

    def call(self, name: str, **arguments: Any) -> str:
        reply = self.tools[name].invoke(arguments)
        assert isinstance(reply, str)
        return reply

    def keep(self, agent_id: str, reply: object) -> None:
        self.replies.keep(agent_id, reply if isinstance(reply, str) else json.dumps(reply))

    def seed(self, count: int = 3) -> list[str]:
        refs = UNIT_REFS[:count]
        reply = self.call("add_units", units=[new_unit_arguments(item) for item in refs])
        assert not reply.startswith("error"), reply
        return [self.scripts.coverage_id(item) for item in refs]

    def ledger(self) -> list[dict[str, Any]]:
        units: list[dict[str, Any]] = json.loads((self.output / LEDGER).read_text(encoding="utf-8"))
        return units

    def unit(self, coverage_id: str) -> dict[str, Any]:
        return next(unit for unit in self.ledger() if unit["coverage_id"] == coverage_id)

    def records(self) -> list[dict[str, Any]]:
        path = self.output / FINDINGS
        records: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
        return records

    def raw(self, name: str) -> str | None:
        path = self.output / name
        return path.read_text(encoding="utf-8") if path.exists() else None

    def passes_the_validators(self) -> None:
        ledger = self.scripts.validate_coverage_ledger(self.output / LEDGER)
        assert ledger.passed, ledger.output
        findings = self.scripts.validate_findings(self.output / FINDINGS)
        assert findings.passed, findings.output


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    return Bench(tmp_path, NodeSkillScripts(skill_path("security-audit")))


def hunted(bench: Bench) -> list[str]:
    """Three units, the first two candidates of hunter-1 with a fingerprint each, and the records
    the tests need to be allowed."""
    ids = bench.seed()
    reply = hunter_reply(
        [
            hunter_entry(ids[0], "candidate", (FIRST,)),
            hunter_entry(ids[1], "candidate", (SECOND,)),
            hunter_entry(ids[2]),
        ],
        [hunter_candidate(FIRST), hunter_candidate(SECOND)],
    )
    bench.keep("hunter-1", reply)
    answer = bench.call("apply_reply", agent_id="hunter-1")
    assert not answer.startswith("error"), answer
    return ids


@needs_node
def test_apply_reply_is_a_tool_of_one_argument(bench: Bench) -> None:
    assert bench.tools["apply_reply"].description
    assert sorted(bench.tools["apply_reply"].args) == ["agent_id"]


@needs_node
def test_a_hunters_reply_gives_each_unit_its_disposition_paths_checks_fingerprints_and_facts(
    bench: Bench,
) -> None:
    ids = bench.seed()
    entries = [
        hunter_entry(ids[0], "candidate", (FIRST,), ("The sandbox is missing.",)),
        hunter_entry(ids[1], "blocked", (), ("The handler is generated.",)),
        hunter_entry(ids[2]),
    ]
    bench.keep("hunter-1", hunter_reply(entries, [hunter_candidate(FIRST)]))

    reply = bench.call("apply_reply", agent_id="hunter-1")

    assert not reply.startswith("error"), reply
    for entry in entries:
        unit = bench.unit(entry["coverage_id"])
        assert unit["status"] == entry["disposition"]
        assert unit["agent_id"] == "hunter-1"
        assert unit["reviewed_paths"] == entry["reviewed_paths"]
        assert unit["local_checks"] == entry["checks"]
        assert unit["result_fingerprints"] == entry["candidate_fingerprints"]
        assert unit["unresolved"] == entry["unresolved"]
    run = bench.scripts.validate_coverage_ledger(bench.output / LEDGER)
    assert run.passed, run.output


@needs_node
def test_the_summary_names_each_unit_with_its_status_and_fingerprints(bench: Bench) -> None:
    ids = bench.seed()
    bench.keep(
        "hunter-1",
        hunter_reply(
            [
                hunter_entry(ids[0], "candidate", (FIRST,)),
                hunter_entry(ids[1]),
                hunter_entry(ids[2]),
            ],
            [hunter_candidate(FIRST)],
        ),
    )

    reply = bench.call("apply_reply", agent_id="hunter-1")

    lines = reply.splitlines()
    assert any(line.startswith("u1 candidate") and FIRST in line for line in lines)
    assert any(line.startswith("u2 covered") for line in lines)
    assert any(line.startswith("u3 covered") for line in lines)
    assert len(reply) < 800


@needs_node
def test_the_uncovered_and_the_hardening_of_a_hunter_come_back_in_full(bench: Bench) -> None:
    ids = bench.seed(1)
    uncovered = {
        "surface": "A background job that reads uploads",
        "boundary": "Only the owner's uploads are read",
        "subsystem": "worker",
        "attack_class": "Injection",
        "starting_paths": ["src/jobs/upload.ts"],
        "reason": "The job has its own trust boundary.",
    }
    bench.keep(
        "hunter-1",
        hunter_reply(
            [hunter_entry(ids[0])],
            hardening=["Cookie lacks SameSite.", "No HSTS."],
            uncovered=[uncovered],
        ),
    )

    reply = bench.call("apply_reply", agent_id="hunter-1")

    assert json.dumps(uncovered) in reply
    assert "Cookie lacks SameSite." in reply
    assert "No HSTS." in reply


@needs_node
def test_a_reply_that_names_a_unit_twice_is_refused_whole(bench: Bench) -> None:
    ids = bench.seed()
    before = bench.raw(LEDGER)
    bench.keep(
        "hunter-1",
        hunter_reply([hunter_entry(ids[0]), hunter_entry(ids[0]), hunter_entry(ids[1])]),
    )

    reply = bench.call("apply_reply", agent_id="hunter-1")

    assert reply.startswith("error:")
    assert "twice" in reply
    assert bench.raw(LEDGER) == before


@needs_node
def test_a_reply_that_names_a_unit_that_is_not_in_the_ledger_is_refused_whole(
    bench: Bench,
) -> None:
    ids = bench.seed()
    before = bench.raw(LEDGER)
    bench.keep("hunter-1", hunter_reply([hunter_entry(ids[0]), hunter_entry("no-such-unit")]))

    reply = bench.call("apply_reply", agent_id="hunter-1")

    assert reply.startswith("error:")
    assert "no-such-unit" in reply
    assert bench.raw(LEDGER) == before


@needs_node
def test_a_reply_that_names_a_unit_of_another_sub_agent_is_refused_whole(bench: Bench) -> None:
    ids = bench.seed()
    bench.keep("hunter-2", hunter_reply([hunter_entry(ids[0], agent_id="hunter-2")]))
    assert not bench.call("apply_reply", agent_id="hunter-2").startswith("error")
    before = bench.raw(LEDGER)
    bench.keep("hunter-1", hunter_reply([hunter_entry(ids[0]), hunter_entry(ids[1])]))

    reply = bench.call("apply_reply", agent_id="hunter-1")

    assert reply.startswith("error:")
    assert "hunter-2" in reply
    assert bench.raw(LEDGER) == before


@needs_node
def test_a_unit_that_breaks_the_validator_goes_back_to_planned_and_the_others_are_applied(
    bench: Bench,
) -> None:
    ids = bench.seed()
    bench.keep(
        "hunter-1",
        hunter_reply(
            [
                hunter_entry(ids[0], "covered", (), ("A fact is still open.",)),
                hunter_entry(ids[1], "candidate", (FIRST,)),
                hunter_entry(ids[2]),
            ],
            [hunter_candidate(FIRST)],
        ),
    )

    reply = bench.call("apply_reply", agent_id="hunter-1")

    assert not reply.startswith("error"), reply
    back = bench.unit(ids[0])
    assert back["status"] == "planned"
    assert back["agent_id"] is None
    for name in ("reviewed_paths", "local_checks", "result_fingerprints", "unresolved"):
        assert back[name] == []
    assert bench.unit(ids[1])["status"] == "candidate"
    assert bench.unit(ids[2])["status"] == "covered"
    line = next(line for line in reply.splitlines() if line.startswith("u1"))
    assert "planned" in line
    assert "unresolved" in line
    assert "back" in line
    run = bench.scripts.validate_coverage_ledger(bench.output / LEDGER)
    assert run.passed, run.output


@needs_node
def test_a_unit_with_a_disposition_the_skill_does_not_know_goes_back_to_planned(
    bench: Bench,
) -> None:
    ids = bench.seed(2)
    bench.keep(
        "hunter-1",
        hunter_reply([hunter_entry(ids[0], "done"), hunter_entry(ids[1])]),
    )

    reply = bench.call("apply_reply", agent_id="hunter-1")

    assert not reply.startswith("error"), reply
    assert bench.unit(ids[0])["status"] == "planned"
    assert bench.unit(ids[1])["status"] == "covered"
    assert "disposition" in reply


@needs_node
def test_a_reply_that_is_no_hunters_reply_is_refused_with_the_reason(bench: Bench) -> None:
    bench.seed()
    bench.keep("a", {"units": "none"})
    bench.keep("b", {"something": "else"})
    bench.keep("c", "Prose, not JSON: the router is fine.")

    replies = [bench.call("apply_reply", agent_id=agent_id) for agent_id in "abc"]

    assert all(reply.startswith("error:") for reply in replies), replies
    assert "hunter" in replies[0]
    assert "decision" in replies[1] or "hunter" in replies[1]
    assert "JSON" in replies[2]


@needs_node
def test_apply_reply_for_an_agent_with_no_reply_says_which_replies_there_are(
    bench: Bench,
) -> None:
    bench.keep("hunter-1", {"units": []})

    reply = bench.call("apply_reply", agent_id="hunter-9")

    assert reply.startswith("error:")
    assert "hunter-9" in reply
    assert "hunter-1" in reply


@needs_node
def test_the_candidates_of_a_hunter_are_listed_by_the_overview(bench: Bench) -> None:
    hunted(bench)

    overview = bench.call("ledger_overview")

    lines = overview.splitlines()
    first = next(line for line in lines if line.startswith(FIRST) and "hunter-1" in line)
    assert "needs_validation" in first
    assert "Unchecked parsed size" in first
    assert "no record" in first
    assert any(line.startswith(SECOND) and "hunter-1" in line for line in lines)


@needs_node
def test_a_candidate_whose_unit_went_back_is_not_listed_by_the_overview(bench: Bench) -> None:
    ids = bench.seed(2)
    bench.keep(
        "hunter-1",
        hunter_reply(
            [
                hunter_entry(ids[0], "covered", (FIRST,)),
                hunter_entry(ids[1]),
            ],
            [hunter_candidate(FIRST)],
        ),
    )

    bench.call("apply_reply", agent_id="hunter-1")

    assert FIRST not in bench.call("ledger_overview")


@needs_node
def test_a_candidate_verifiers_reply_is_written_as_a_record_in_fingerprint_order(
    bench: Bench,
) -> None:
    hunted(bench)
    bench.keep("verifier-2", candidate_verdict("rejected", rejected_record(FIRST)))
    bench.keep("verifier-1", candidate_verdict("needs_validation", needs_validation_record(SECOND)))

    second = bench.call("apply_reply", agent_id="verifier-1")
    first = bench.call("apply_reply", agent_id="verifier-2")

    assert not second.startswith("error"), second
    assert not first.startswith("error"), first
    assert [(record["fingerprint"], record["verdict"]) for record in bench.records()] == [
        (FIRST, "rejected"),
        (SECOND, "needs_validation"),
    ]
    bench.passes_the_validators()
    assert FIRST in first
    assert "rejected" in first


@needs_node
def test_the_decision_of_a_verifier_is_the_verdict_of_the_record(bench: Bench) -> None:
    hunted(bench)
    record = {**needs_validation_record(FIRST), "verdict": "rejected"}
    bench.keep("verifier-1", candidate_verdict("needs_validation", record))

    reply = bench.call("apply_reply", agent_id="verifier-1")

    assert not reply.startswith("error"), reply
    [written] = bench.records()
    assert written["verdict"] == "needs_validation"


@needs_node
def test_each_live_unit_that_lists_the_fingerprint_gets_one_check_owned_by_the_verifier(
    bench: Bench,
) -> None:
    ids = bench.seed(3)
    bench.keep(
        "hunter-1",
        hunter_reply(
            [
                hunter_entry(ids[0], "candidate", (FIRST,)),
                hunter_entry(ids[1], "candidate", (FIRST, SECOND)),
                hunter_entry(ids[2]),
            ],
            [hunter_candidate(FIRST)],
        ),
    )
    bench.call("apply_reply", agent_id="hunter-1")
    record = needs_validation_record(FIRST)
    bench.keep("verifier-1", candidate_verdict("needs_validation", record))

    reply = bench.call("apply_reply", agent_id="verifier-1")

    assert not reply.startswith("error"), reply
    for coverage_id in ids[:2]:
        unit = bench.unit(coverage_id)
        mine = [check for check in unit["local_checks"] if check["agent_id"] == "verifier-1"]
        [check] = mine
        assert check["method"] == "source"
        assert check["artifact"] is None
        assert check["reviewed_paths"] == ["src/handler.c"]
        assert check["invariant"] == record["title"]
        assert check["result"].startswith("needs_validation: ")
        assert record["description"] in check["result"]
        assert "src/handler.c" in unit["reviewed_paths"]
        assert unit["agent_id"] == "hunter-1"
    assert [c["agent_id"] for c in bench.unit(ids[2])["local_checks"]] == ["hunter-1"]
    assert "u1" in reply
    assert "u2" in reply
    bench.passes_the_validators()


@needs_node
def test_applying_the_same_verifier_reply_again_replaces_its_check(bench: Bench) -> None:
    ids = hunted(bench)
    bench.keep("verifier-1", candidate_verdict("needs_validation", needs_validation_record(FIRST)))
    bench.call("apply_reply", agent_id="verifier-1")
    once = bench.unit(ids[0])

    bench.call("apply_reply", agent_id="verifier-1")

    assert bench.unit(ids[0]) == once
    assert len([r for r in bench.records() if r["fingerprint"] == FIRST]) == 1


@needs_node
def test_a_record_is_accepted_when_only_an_archived_attempt_lists_its_fingerprint(
    bench: Bench,
) -> None:
    ids = hunted(bench)
    assert not bench.call(
        "reassign_unit", unit="u1", reason="The hunter stopped early."
    ).startswith("error")
    bench.keep("verifier-1", candidate_verdict("rejected", rejected_record(FIRST)))

    reply = bench.call("apply_reply", agent_id="verifier-1")

    assert not reply.startswith("error"), reply
    assert [record["fingerprint"] for record in bench.records()] == [FIRST]
    unit = bench.unit(ids[0])
    assert unit["status"] == "planned"
    assert unit["local_checks"] == []
    assert unit["attempts"][0]["local_checks"][0]["agent_id"] == "hunter-1"
    bench.passes_the_validators()


@needs_node
def test_a_confirmed_decision_is_refused_and_nothing_changes(bench: Bench) -> None:
    hunted(bench)
    ledger = bench.raw(LEDGER)
    bench.keep("verifier-1", candidate_verdict("confirmed", confirmed_record(FIRST)))

    reply = bench.call("apply_reply", agent_id="verifier-1")

    assert reply.startswith("error:")
    assert "confirmed" in reply
    assert bench.raw(LEDGER) == ledger
    assert not (bench.output / FINDINGS).exists() or bench.records() == []


@needs_node
def test_a_record_whose_fingerprint_no_unit_lists_is_refused(bench: Bench) -> None:
    hunted(bench)
    ledger = bench.raw(LEDGER)
    bench.keep("verifier-1", candidate_verdict("rejected", rejected_record(THIRD)))

    reply = bench.call("apply_reply", agent_id="verifier-1")

    assert reply.startswith("error:")
    assert THIRD in reply
    assert bench.raw(LEDGER) == ledger
    assert not (bench.output / FINDINGS).exists() or bench.records() == []


@needs_node
def test_a_record_the_findings_validator_refuses_adds_no_check_to_the_ledger(
    bench: Bench,
) -> None:
    hunted(bench)
    ledger = bench.raw(LEDGER)
    record = needs_validation_record(FIRST)
    del record["blockers"]
    bench.keep("verifier-1", candidate_verdict("needs_validation", record))

    reply = bench.call("apply_reply", agent_id="verifier-1")

    assert reply.startswith("error:")
    assert "blockers" in reply
    assert bench.raw(LEDGER) == ledger
    assert not (bench.output / FINDINGS).exists() or bench.records() == []


@needs_node
def test_a_long_description_is_cut_in_the_check_and_the_ledger_still_passes(
    bench: Bench,
) -> None:
    ids = hunted(bench)
    record = {**needs_validation_record(FIRST), "description": "word " * 3000}
    bench.keep("verifier-1", candidate_verdict("needs_validation", record))

    reply = bench.call("apply_reply", agent_id="verifier-1")

    assert not reply.startswith("error"), reply
    check = bench.unit(ids[0])["local_checks"][-1]
    assert len(check["result"]) <= 4096
    assert bench.records()[0]["description"] == record["description"]
    bench.passes_the_validators()


@needs_node
def test_a_record_verifiers_replace_puts_its_record_in_place_of_the_one_it_checked(
    bench: Bench,
) -> None:
    hunted(bench)
    bench.keep("verifier-1", candidate_verdict("needs_validation", needs_validation_record(FIRST)))
    bench.call("apply_reply", agent_id="verifier-1")
    changed = {**needs_validation_record(FIRST), "title": "A better title"}
    bench.keep(
        "final-1", {"decision": "replace", "reason": "The title was vague.", "record": changed}
    )

    reply = bench.call("apply_reply", agent_id="final-1")

    assert not reply.startswith("error"), reply
    [record] = bench.records()
    assert record["title"] == "A better title"
    bench.passes_the_validators()


@needs_node
def test_a_record_verifiers_verified_changes_nothing(bench: Bench) -> None:
    ids = hunted(bench)
    bench.keep("verifier-1", candidate_verdict("needs_validation", needs_validation_record(FIRST)))
    bench.call("apply_reply", agent_id="verifier-1")
    ledger, findings = bench.raw(LEDGER), bench.raw(FINDINGS)
    bench.keep("final-1", {"decision": "verified", "fingerprint": FIRST})

    reply = bench.call("apply_reply", agent_id="final-1")

    assert not reply.startswith("error"), reply
    assert "verified" in reply
    assert bench.raw(LEDGER) == ledger
    assert bench.raw(FINDINGS) == findings
    assert bench.unit(ids[0])["local_checks"][-1]["agent_id"] == "verifier-1"


@needs_node
def test_a_replacement_with_another_fingerprint_is_taken_only_when_a_unit_lists_it(
    bench: Bench,
) -> None:
    hunted(bench)
    bench.keep("verifier-1", candidate_verdict("needs_validation", needs_validation_record(FIRST)))
    bench.call("apply_reply", agent_id="verifier-1")
    findings = bench.raw(FINDINGS)
    other = {
        "decision": "replace",
        "reason": "A different root cause.",
        "record": rejected_record(THIRD),
    }
    bench.keep("final-1", other)

    refused = bench.call("apply_reply", agent_id="final-1")
    bench.keep(
        "final-2",
        {
            "decision": "replace",
            "reason": "Another unit's root cause.",
            "record": needs_validation_record(SECOND),
        },
    )
    taken = bench.call("apply_reply", agent_id="final-2")

    assert refused.startswith("error:")
    assert THIRD in refused
    assert bench.raw(FINDINGS) != findings
    assert not taken.startswith("error"), taken
    assert [record["fingerprint"] for record in bench.records()] == [FIRST, SECOND]


@needs_node
def test_a_reply_of_no_known_kind_is_refused_with_the_reason(bench: Bench) -> None:
    hunted(bench)
    bench.keep("x", {"decision": "maybe", "record": needs_validation_record(FIRST)})
    bench.keep("y", {"decision": "replace", "reason": "no record"})

    replies = [bench.call("apply_reply", agent_id=agent_id) for agent_id in "xy"]

    assert all(reply.startswith("error:") for reply in replies), replies
    assert not (bench.output / FINDINGS).exists() or bench.records() == []


class Switchable(NodeSkillScripts):
    stopped = False

    def validate_coverage_ledger(self, path: Path) -> ScriptRun:
        if self.stopped:
            return ScriptRun(exit_code=NOT_RUN, output="node is gone")
        return super().validate_coverage_ledger(path)


@needs_node
def test_a_validator_that_cannot_run_ends_the_node_instead_of_refusing_the_reply(
    tmp_path: Path,
) -> None:
    scripts = Switchable(skill_path("security-audit"))
    broken = Bench(tmp_path, scripts)
    ids = broken.seed(1)
    before = broken.raw(LEDGER)
    broken.keep("hunter-1", hunter_reply([hunter_entry(ids[0])]))
    scripts.stopped = True

    with pytest.raises(ToolUnavailableError, match="node is gone"):
        broken.call("apply_reply", agent_id="hunter-1")

    assert broken.raw(LEDGER) == before


def local_check(agent_id: str = "hunter-1") -> dict[str, Any]:
    return {
        **source_check(agent_id),
        "method": "local",
        "artifact": f"agents/{agent_id}/artifacts/poc.txt",
    }


@needs_node
def test_apply_reply_reads_no_file_outside_the_replies_folder(bench: Bench) -> None:
    bench.seed()
    ids = [bench.scripts.coverage_id(refs) for refs in UNIT_REFS[:3]]
    outside = bench.replies.folder.parent / "elsewhere.json"
    outside.write_text(json.dumps(hunter_reply([hunter_entry(ids[0])])), encoding="utf-8")
    ledger = bench.raw(LEDGER)

    for name in ("../elsewhere", "..", "a/b", "Hunter-1", ""):
        reply = bench.call("apply_reply", agent_id=name)
        assert reply.startswith("error:"), reply
        assert "agent_id" in reply

    assert bench.raw(LEDGER) == ledger


@needs_node
def test_a_candidate_verifier_that_loses_its_unit_in_between_leaves_no_check_without_its_record(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = hunted(bench)
    bench.keep("verifier-1", candidate_verdict("needs_validation", needs_validation_record(FIRST)))
    original = bench.folders.rewrite_file
    fired: list[str] = []

    def rewrite(path: str, transform: Any, *, create: bool = False) -> str:
        done = original(path, transform, create=create)
        if path.endswith(LEDGER) and not fired:
            fired.append(path)
            bench.call(
                "update_unit",
                unit=ids[0],
                fields={"status": "covered", "result_fingerprints": []},
            )
        return done

    monkeypatch.setattr(bench.folders, "rewrite_file", rewrite)

    bench.call("apply_reply", agent_id="verifier-1")

    held = {check["agent_id"] for unit in bench.ledger() for check in unit["local_checks"]} - {
        "hunter-1"
    }
    saved = {record["fingerprint"] for record in json.loads(bench.raw(FINDINGS) or "[]")}
    assert (FIRST in saved) == ("verifier-1" in held)


@needs_node
def test_a_unit_that_another_hunter_owns_by_the_time_the_reply_comes_is_left_alone(
    bench: Bench,
) -> None:
    ids = bench.seed()
    bench.ledger_tools.claim([ids[0], ids[1]], "hunter-1")
    bench.call("update_unit", unit=ids[0], fields={"status": "planned", "agent_id": None})
    bench.ledger_tools.claim([ids[0]], "hunter-2")
    reply = json.dumps(hunter_reply([hunter_entry(ids[0]), hunter_entry(ids[1])]))

    summary = bench.ledger_tools.settle(reply, "hunter-1", [ids[0], ids[1]])

    taken = bench.unit(ids[0])
    assert (taken["status"], taken["agent_id"]) == ("in_progress", "hunter-2")
    assert bench.unit(ids[1])["status"] == "covered"
    line = next(line for line in summary.splitlines() if line.startswith("u1"))
    assert "hunter-2" in line
    run = bench.scripts.validate_coverage_ledger(bench.output / LEDGER)
    assert run.passed, run.output


@needs_node
def test_a_reply_muninn_applied_for_a_hunter_given_units_is_not_applied_again_by_hand(
    bench: Bench,
) -> None:
    ids = bench.seed()
    bench.ledger_tools.claim([ids[0]], "hunter-1")
    reply = hunter_reply([hunter_entry(ids[0]), hunter_entry(ids[1])])
    bench.ledger_tools.settle(json.dumps(reply), "hunter-1", [ids[0]])
    bench.keep("hunter-1", reply)
    ledger = bench.raw(LEDGER)

    answer = bench.call("apply_reply", agent_id="hunter-1")

    assert answer.startswith("error:")
    assert "units" in answer
    assert bench.raw(LEDGER) == ledger
    assert bench.unit(ids[1])["status"] == "planned"


@needs_node
def test_a_hunter_check_with_method_local_sends_its_unit_back_to_planned(bench: Bench) -> None:
    ids = bench.seed(2)
    wrong = {**hunter_entry(ids[0]), "checks": [local_check()]}
    bench.keep("hunter-1", hunter_reply([wrong, hunter_entry(ids[1])]))

    reply = bench.call("apply_reply", agent_id="hunter-1")

    assert not reply.startswith("error"), reply
    assert bench.unit(ids[0])["status"] == "planned"
    assert bench.unit(ids[1])["status"] == "covered"
    assert "local" in reply


@needs_node
def test_a_hunter_check_with_method_local_is_a_problem_while_the_hunter_can_fix_it(
    bench: Bench,
) -> None:
    ids = bench.seed(1)
    wrong = {**hunter_entry(ids[0]), "checks": [local_check()]}
    reply = json.dumps(hunter_reply([wrong]))

    problems = bench.ledger_tools.hunter_problems(reply, "hunter-1", [ids[0]])

    assert any("local" in problem for problem in problems)


@needs_node
def test_text_that_cannot_be_encoded_sends_only_its_unit_back_to_planned(bench: Bench) -> None:
    ids = bench.seed(2)
    broken = hunter_entry(ids[0])
    broken["checks"][0]["result"] = "lone surrogate \ud800 here"
    reply = json.dumps(hunter_reply([broken, hunter_entry(ids[1])]))
    bench.ledger_tools.claim([ids[0], ids[1]], "hunter-1")

    summary = bench.ledger_tools.settle(reply, "hunter-1", [ids[0], ids[1]])

    assert bench.unit(ids[0])["status"] == "planned"
    assert bench.unit(ids[1])["status"] == "covered"
    assert "UTF-8" in summary
    problems = bench.ledger_tools.hunter_problems(reply, "hunter-1", [ids[0], ids[1]])
    assert any("UTF-8" in problem for problem in problems)


@needs_node
def test_a_check_is_cut_to_the_validators_limit_in_utf_16_units(bench: Bench) -> None:
    ids = hunted(bench)
    record = {**needs_validation_record(FIRST), "description": "\U0001f600" * 2040}
    bench.keep("verifier-1", candidate_verdict("needs_validation", record))

    reply = bench.call("apply_reply", agent_id="verifier-1")

    assert not reply.startswith("error"), reply
    check = bench.unit(ids[0])["local_checks"][-1]
    assert len(check["result"].encode("utf-16-le")) // 2 <= 4096
    bench.passes_the_validators()


def _without_blockers() -> dict[str, Any]:
    record = needs_validation_record(FIRST)
    del record["blockers"]
    return candidate_verdict("needs_validation", record)


@needs_node
@pytest.mark.parametrize(
    ("reply", "wanted"),
    [
        (candidate_verdict("confirmed", confirmed_record(FIRST)), "confirmed"),
        (candidate_verdict("rejected", rejected_record(THIRD)), THIRD),
        (_without_blockers(), "blockers"),
    ],
    ids=["confirmed record", "fingerprint no unit lists", "validator refuses"],
)
def test_the_problem_of_a_candidate_reply_is_what_apply_reply_refuses_it_with_and_saves_nothing(
    bench: Bench, reply: dict[str, Any], wanted: str
) -> None:
    hunted(bench)
    ledger, findings = bench.raw(LEDGER), bench.raw(FINDINGS)
    bench.keep("verifier-1", reply)

    problem = bench.ledger_tools.reply_problem(json.dumps(reply), "verifier-1")

    assert problem is not None
    assert wanted in problem
    assert (bench.raw(LEDGER), bench.raw(FINDINGS)) == (ledger, findings)
    refused = bench.call("apply_reply", agent_id="verifier-1")
    assert refused == f"error: {problem}"


@needs_node
def test_a_candidate_reply_that_apply_reply_would_apply_has_no_problem_and_saves_nothing(
    bench: Bench,
) -> None:
    hunted(bench)
    ledger, findings = bench.raw(LEDGER), bench.raw(FINDINGS)
    reply = candidate_verdict("needs_validation", needs_validation_record(FIRST))
    bench.keep("verifier-1", reply)

    problem = bench.ledger_tools.reply_problem(json.dumps(reply), "verifier-1")

    assert problem is None
    assert (bench.raw(LEDGER), bench.raw(FINDINGS)) == (ledger, findings)
    assert not bench.call("apply_reply", agent_id="verifier-1").startswith("error")
    assert [record["fingerprint"] for record in bench.records()] == [FIRST]


@needs_node
def test_a_validator_that_cannot_run_ends_the_node_also_when_a_reply_is_only_checked(
    tmp_path: Path,
) -> None:
    scripts = Switchable(skill_path("security-audit"))
    broken = Bench(tmp_path, scripts)
    hunted(broken)
    scripts.stopped = True
    reply = candidate_verdict("needs_validation", needs_validation_record(FIRST))

    with pytest.raises(ToolUnavailableError, match="node is gone"):
        broken.ledger_tools.reply_problem(json.dumps(reply), "verifier-1")


@needs_node
def test_a_candidate_reply_whose_trace_and_evidence_are_not_lists_is_refused_with_a_reason(
    bench: Bench,
) -> None:
    hunted(bench)
    ledger, findings = bench.raw(LEDGER), bench.raw(FINDINGS)
    record = {**needs_validation_record(FIRST), "trace": True, "evidence": "none"}
    bench.keep("verifier-1", candidate_verdict("needs_validation", record))

    refused = bench.call("apply_reply", agent_id="verifier-1")

    assert refused.startswith("error:"), refused
    assert "TypeError" not in refused
    assert (bench.raw(LEDGER), bench.raw(FINDINGS)) == (ledger, findings)


@needs_node
def test_the_problem_of_a_replacement_is_what_apply_reply_refuses_it_with_and_saves_nothing(
    bench: Bench,
) -> None:
    hunted(bench)
    bench.keep("verifier-1", candidate_verdict("needs_validation", needs_validation_record(FIRST)))
    bench.call("apply_reply", agent_id="verifier-1")
    ledger, findings = bench.raw(LEDGER), bench.raw(FINDINGS)
    wrong = {"decision": "replace", "reason": "Vague.", "record": {"fingerprint": FIRST}}
    right = {**wrong, "record": {**needs_validation_record(FIRST), "title": "A better title"}}
    bench.keep("final-1", wrong)
    bench.keep("final-2", right)

    problem = bench.ledger_tools.reply_problem(json.dumps(wrong), "final-1")
    nothing = bench.ledger_tools.reply_problem(json.dumps(right), "final-2")

    assert problem is not None
    assert nothing is None
    assert (bench.raw(LEDGER), bench.raw(FINDINGS)) == (ledger, findings)
    assert bench.call("apply_reply", agent_id="final-1") == f"error: {problem}"
