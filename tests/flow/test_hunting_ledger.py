import json
from pathlib import Path
from typing import Any

import pytest
from test_apply_reply import FIRST, Bench
from test_hunting_time import Clock

from audit_fixtures import (
    UNIT_REFS,
    candidate_verdict,
    hunter_entry,
    hunter_reply,
    needs_node,
    new_unit_arguments,
    rejected_record,
)
from muninn.adapters.node_scripts import NodeSkillScripts
from muninn.core.skills import skill_path
from muninn.flow.hunting import HUNTING_TIME_OVER, HuntingTime
from muninn.flow.ledger_tools import LedgerTools


class Limited(Bench):
    def __init__(self, root: Path, scripts: NodeSkillScripts, clock: Clock) -> None:
        super().__init__(root, scripts)
        self.clock = clock
        self.hunting = HuntingTime(10, clock)
        self.ledger_tools = LedgerTools(
            self.folders,
            self.output,
            scripts,
            root / "node" / "handles.json",
            self.replies,
            self.hunting,
        )
        self.ledger_tools.start()
        self.tools = {tool.name: tool for tool in self.ledger_tools.tools()}

    def statuses(self) -> list[str]:
        return [unit["status"] for unit in self.ledger()]


@pytest.fixture
def limited(tmp_path: Path) -> Limited:
    return Limited(tmp_path, NodeSkillScripts(skill_path("security-audit")), Clock())


def deferred_by_the_limit(unit: dict[str, object]) -> bool:
    return (
        unit["status"] == "deferred"
        and unit["agent_id"] is None
        and unit["unresolved"] == [HUNTING_TIME_OVER]
        and unit["reviewed_paths"] == []
        and unit["local_checks"] == []
    )


@needs_node
def test_before_the_limit_the_overview_says_how_much_hunting_time_is_left(
    limited: Limited,
) -> None:
    limited.seed()
    limited.clock.pass_minutes(2.5)

    reply = limited.call("ledger_overview")

    assert reply.splitlines()[-1] == "hunting time left: 7.5 minutes of 10"
    assert limited.statuses() == ["planned"] * 3


@needs_node
def test_a_ledger_tool_call_after_the_limit_defers_every_planned_unit_and_the_ledger_stays_valid(
    limited: Limited,
) -> None:
    limited.seed()
    limited.clock.pass_minutes(10)

    reply = limited.call("ledger_overview")

    assert all(deferred_by_the_limit(unit) for unit in limited.ledger())
    assert limited.statuses() == ["deferred"] * 3
    assert "3 deferred" in reply
    assert "hunting time" in reply
    limited.passes_the_validators()
    assert limited.ledger_tools.deferred_for_the_limit() == 3


@needs_node
@pytest.mark.parametrize("tool", ["update_unit", "put_record", "remove_record"])
def test_every_ledger_tool_defers_the_planned_units_after_the_limit(
    limited: Limited, tool: str
) -> None:
    ids = limited.seed()
    limited.clock.pass_minutes(10)
    calls: dict[str, dict[str, Any]] = {
        "update_unit": {"unit": ids[0], "fields": {"unresolved": ["Left open."]}},
        "put_record": {"record": rejected_record(FIRST)},
        "remove_record": {"fingerprint": FIRST},
    }

    limited.call(tool, **calls[tool])

    assert limited.statuses() == ["deferred"] * 3
    limited.passes_the_validators()


@needs_node
def test_a_unit_that_a_running_hunter_holds_keeps_its_hunter_after_the_limit(
    limited: Limited,
) -> None:
    ids = limited.seed()
    limited.ledger_tools.claim([ids[0]], "hunter-1")
    limited.clock.pass_minutes(11)

    limited.call("ledger_overview")

    [held] = [unit for unit in limited.ledger() if unit["coverage_id"] == ids[0]]
    assert (held["status"], held["agent_id"]) == ("in_progress", "hunter-1")
    assert sorted(limited.statuses()) == ["deferred", "deferred", "in_progress"]
    limited.passes_the_validators()


@needs_node
def test_a_hunter_that_ends_after_the_limit_has_its_reply_applied_and_the_rest_deferred(
    limited: Limited,
) -> None:
    ids = limited.seed()
    limited.ledger_tools.claim([ids[0]], "hunter-1")
    limited.clock.pass_minutes(11)
    reply = hunter_reply([hunter_entry(ids[0])])
    summary = limited.ledger_tools.settle(json.dumps(reply), "hunter-1", [ids[0]])

    assert "covered" in summary
    assert limited.unit(ids[0])["status"] == "covered"
    assert [unit["status"] for unit in limited.ledger() if unit["coverage_id"] != ids[0]] == [
        "deferred",
        "deferred",
    ]
    limited.passes_the_validators()


@needs_node
def test_a_unit_that_goes_back_to_planned_after_the_limit_is_deferred(limited: Limited) -> None:
    ids = limited.seed()
    limited.ledger_tools.claim([ids[0]], "hunter-1")
    limited.clock.pass_minutes(11)

    limited.ledger_tools.settle(json.dumps({"nothing": "useful"}), "hunter-1", [ids[0]])

    assert deferred_by_the_limit(limited.unit(ids[0]))
    limited.passes_the_validators()


@needs_node
def test_a_reply_after_the_limit_shows_the_ledger_as_it_is_and_the_next_call_defers(
    limited: Limited,
) -> None:
    ids = limited.seed(1)
    limited.clock.pass_minutes(11)
    limited.call("ledger_overview")
    assert limited.statuses() == ["deferred"]

    reply = limited.call("update_unit", unit=ids[0], fields={"status": "planned", "unresolved": []})

    assert not reply.startswith("error"), reply
    assert "planned" in reply
    assert limited.statuses() == ["planned"]
    limited.call("ledger_overview")
    assert deferred_by_the_limit(limited.unit(ids[0]))
    limited.passes_the_validators()


@needs_node
def test_add_units_after_the_limit_adds_them_as_deferred_and_says_so(limited: Limited) -> None:
    limited.clock.pass_minutes(10)

    reply = limited.call("add_units", units=[new_unit_arguments(refs) for refs in UNIT_REFS[:2]])

    assert not reply.startswith("error"), reply
    assert "deferred" in reply
    assert HUNTING_TIME_OVER in reply
    assert limited.statuses() == ["deferred"] * 2
    assert all(deferred_by_the_limit(unit) for unit in limited.ledger())
    limited.passes_the_validators()
    assert limited.ledger_tools.deferred_for_the_limit() == 2


@needs_node
def test_add_units_after_the_limit_keeps_a_unit_that_is_not_hunted_for_another_reason(
    limited: Limited,
) -> None:
    limited.clock.pass_minutes(10)
    skipped = new_unit_arguments(
        UNIT_REFS[0], status="out_of_scope", unresolved=["Outside the source boundary."]
    )

    limited.call("add_units", units=[skipped, new_unit_arguments(UNIT_REFS[1])])

    by_status = {unit["status"]: unit for unit in limited.ledger()}
    assert by_status["out_of_scope"]["unresolved"] == ["Outside the source boundary."]
    assert deferred_by_the_limit(by_status["deferred"])
    assert limited.ledger_tools.deferred_for_the_limit() == 1


@needs_node
def test_add_units_before_the_limit_adds_planned_units(limited: Limited) -> None:
    limited.call("add_units", units=[new_unit_arguments(UNIT_REFS[0])])

    assert limited.statuses() == ["planned"]
    assert limited.ledger_tools.deferred_for_the_limit() == 0


@needs_node
def test_reassign_unit_after_the_limit_is_refused_and_the_unit_keeps_its_evidence(
    limited: Limited,
) -> None:
    ids = limited.seed(1)
    limited.keep("hunter-1", hunter_reply([hunter_entry(ids[0])]))
    assert not limited.call("apply_reply", agent_id="hunter-1").startswith("error")
    before = limited.raw("coverage-ledger.json")
    limited.clock.pass_minutes(10)

    reply = limited.call("reassign_unit", unit=ids[0], reason="The hunter stopped early.")

    assert reply.startswith("error:")
    assert "hunting time" in reply
    assert limited.raw("coverage-ledger.json") == before
    assert limited.unit(ids[0])["status"] == "covered"
    assert limited.unit(ids[0])["local_checks"]


@needs_node
def test_reassign_unit_before_the_limit_works_as_before(limited: Limited) -> None:
    ids = limited.seed(1)
    limited.keep("hunter-1", hunter_reply([hunter_entry(ids[0])]))
    limited.call("apply_reply", agent_id="hunter-1")

    reply = limited.call("reassign_unit", unit=ids[0], reason="The hunter stopped early.")

    assert not reply.startswith("error"), reply
    assert limited.unit(ids[0])["status"] == "planned"


@needs_node
def test_apply_reply_refuses_a_hunters_reply_from_a_sub_agent_that_started_after_the_limit(
    limited: Limited,
) -> None:
    ids = limited.seed()
    limited.clock.pass_minutes(10)
    limited.hunting.note_start("hunter-2")
    limited.keep("hunter-2", hunter_reply([hunter_entry(ids[0], agent_id="hunter-2")]))

    reply = limited.call("apply_reply", agent_id="hunter-2")

    assert reply.startswith("error:")
    assert "hunting time" in reply
    assert deferred_by_the_limit(limited.unit(ids[0]))
    limited.passes_the_validators()


@needs_node
def test_apply_reply_still_applies_a_hunters_reply_from_a_sub_agent_that_started_before_the_limit(
    limited: Limited,
) -> None:
    ids = limited.seed()
    limited.hunting.note_start("hunter-1")
    limited.clock.pass_minutes(10)
    limited.keep("hunter-1", hunter_reply([hunter_entry(ids[0])]))

    reply = limited.call("apply_reply", agent_id="hunter-1")

    assert not reply.startswith("error"), reply
    assert limited.unit(ids[0])["status"] == "covered"
    limited.passes_the_validators()


@needs_node
def test_apply_reply_after_the_limit_still_applies_a_verifiers_reply_of_a_late_sub_agent(
    limited: Limited,
) -> None:
    ids = limited.seed()
    limited.keep(
        "hunter-1",
        hunter_reply(
            [hunter_entry(ids[0], "candidate", (FIRST,)), hunter_entry(ids[1])],
        ),
    )
    limited.hunting.note_start("hunter-1")
    limited.call("apply_reply", agent_id="hunter-1")
    limited.clock.pass_minutes(10)
    limited.hunting.note_start("verifier-1")
    record = rejected_record(FIRST)
    limited.keep("verifier-1", candidate_verdict("rejected", record))

    reply = limited.call("apply_reply", agent_id="verifier-1")

    assert not reply.startswith("error"), reply
    assert [entry["fingerprint"] for entry in limited.records()] == [FIRST]


@needs_node
def test_before_the_limit_a_hunters_reply_is_applied_whoever_started_it(limited: Limited) -> None:
    ids = limited.seed()
    limited.hunting.note_start("hunter-1")
    limited.keep("hunter-1", hunter_reply([hunter_entry(ids[0])]))

    reply = limited.call("apply_reply", agent_id="hunter-1")

    assert not reply.startswith("error"), reply
