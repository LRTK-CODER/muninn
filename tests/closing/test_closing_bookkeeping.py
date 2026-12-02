import re
from typing import Any

from audit_fixtures import (
    ALL_REFS,
    hunter_candidate,
    needs_node,
    needs_validation_record,
)
from closing.closing_support import (
    BOOKKEEPING_TOOLS,
    CANDIDATE_VERIFIER,
    FINAL,
    FINGERPRINTS,
    HUNTER,
    HUNTING_MINUTES,
    LATE_HUNTER,
    OUTPUT_FILES,
    RECORD_VERIFIER,
    VERIFIER,
    Bookkeeping,
    Started,
    audit_scripts,
    first_message,
    read_json,
    result_of,
    said,
    split,
    tool_names,
    tree,
)
from muninn.flow.audit_check import check_audit_output

pytestmark = needs_node

NOTHING_OPEN = {
    "rounds": 0,
    "unfinished_units": 0,
    "unrecorded_fingerprints": 0,
    "missing": [],
    "stale_report": False,
}
CLEAN_CRITIC_RESULT = {"corrections": 0, "missing_units": 0, "reassign_ids": 0}


def unit_ids() -> list[str]:
    return [audit_scripts().coverage_id(refs) for refs in ALL_REFS]


def ledger_of_run(audit: Started) -> dict[str, dict[str, Any]]:
    units = read_json(audit.folder / "coverage-ledger.json")
    return {u["coverage_id"]: u for u in units}


def test_19_the_bookkeeping_run_succeeds_complete_with_four_subagents_and_nothing_open(
    bookkeeping_audit: Bookkeeping,
) -> None:
    audit = bookkeeping_audit.started
    saved = audit.saved
    assert audit.done.code == 0, said(
        "19 the command exits 0 and the run is succeeded",
        (audit.done.code, audit.done.first_line, audit.done.stderr[-300:]),
    )
    assert re.fullmatch(r"Run \S+: succeeded", audit.done.first_line), said(
        "19 the command exits 0 and the run is succeeded",
        (audit.done.code, audit.done.first_line, audit.done.stderr[-300:]),
    )
    assert saved.get("run_status") == "complete", said(
        "19 the result says complete with 4 sub-agents (hunter, two verifiers, critic)", saved
    )
    assert saved.get("subagents") == 4, said(
        "19 the result says complete with 4 sub-agents (hunter, two verifiers, critic)", saved
    )
    assert saved.get("hunting") == {
        "minutes": 10,
        "reached": False,
        "deferred_units": 0,
        "refused_hunters": 0,
    }, said("19 the hunting time was not reached", saved.get("hunting"))
    assert saved.get("records") == {"confirmed": 0, "needs_validation": 1, "rejected": 0}, said(
        "19 the records are one needing validation", saved.get("records")
    )
    assert saved.get("open_work") == NOTHING_OPEN, said("19 nothing open", saved.get("open_work"))
    assert saved.get("coverage_critic") == CLEAN_CRITIC_RESULT, said(
        "19 a clean critic", saved.get("coverage_critic")
    )
    assert audit.passed, said("19 both validators passed", saved)


def test_20_write_file_on_the_ledger_is_refused_and_add_units_made_the_ledger(
    bookkeeping_audit: Bookkeeping,
) -> None:
    audit = bookkeeping_audit.started
    mains = split(audit.requests).mains
    refused = result_of(mains, "write_file", path="/output/coverage-ledger.json")
    ledger = ledger_of_run(audit)
    assert refused.startswith("error"), said(
        "20 the write_file on the ledger reached the fake model as an error tool result "
        "naming the ledger",
        refused[:300],
    )
    assert "coverage-ledger.json" in refused, said(
        "20 the write_file on the ledger reached the fake model as an error tool result "
        "naming the ledger",
        refused[:300],
    )
    assert sorted(ledger) == sorted(unit_ids()), said(
        "20 the ledger on disk holds the three units add_units made, not the written []",
        sorted(ledger),
    )


def test_21_findings_hold_the_record_the_candidate_verifier_gave(
    bookkeeping_audit: Bookkeeping,
) -> None:
    audit = bookkeeping_audit.started
    ids = unit_ids()
    ledger = ledger_of_run(audit)
    records = read_json(audit.folder / "findings.json")
    record = needs_validation_record(FINGERPRINTS[0])
    listing = [u for u in ledger.values() if FINGERPRINTS[0] in u["result_fingerprints"]]
    checks = [c for u in listing for c in u["local_checks"] if c["agent_id"] == VERIFIER]
    assert records == [record], said(
        "21 findings.json holds exactly the record the candidate verifier gave", records
    )
    assert [u["coverage_id"] for u in listing] == [ids[0]], said(
        "21 one unit lists its fingerprint", [(u["coverage_id"], u["status"]) for u in listing]
    )
    assert listing[0]["status"] == "candidate", said(
        "21 that unit is a candidate of hunter-1", listing[0]["status"]
    )
    assert listing[0]["agent_id"] == HUNTER, said(
        "21 that unit is a candidate of hunter-1", listing[0]["status"]
    )
    assert [c["method"] for c in checks] == ["source"], said(
        "21 the unit has a source check owned by verifier-1", checks
    )
    assert checks[0]["invariant"] == record["title"], said(
        "21 the unit has a source check owned by verifier-1", checks
    )


def hunter_record(audit: Started) -> dict[str, Any]:
    for record in audit.subagent_records.values():
        if record.get("agent_id") == HUNTER:
            return record
    return {}


def test_22_the_hunters_units_were_in_progress_while_it_ran_and_took_its_result_after(
    bookkeeping_audit: Bookkeeping,
) -> None:
    audit = bookkeeping_audit.started
    ids = unit_ids()
    ledger = ledger_of_run(audit)
    hunter = hunter_record(audit)
    after = [(ledger[c]["status"], ledger[c]["agent_id"]) for c in ids]
    assert bookkeeping_audit.seen.get("during") == dict.fromkeys(ids, ("in_progress", HUNTER)), (
        said(
            "22 the hunter's units were in_progress for hunter-1 while it ran",
            bookkeeping_audit.seen.get("during"),
        )
    )
    assert after == [("candidate", HUNTER), ("covered", HUNTER), ("covered", HUNTER)], said(
        "22 after it the first unit is a candidate, the others covered, owned by hunter-1", after
    )
    assert (hunter.get("send_backs"), hunter.get("model_calls")) == (0, 1), said(
        "22 its reply was taken at once, with no send-back and one model call",
        (hunter.get("send_backs"), hunter.get("model_calls")),
    )


def test_23_the_main_agent_got_the_summary_of_the_hunter_not_its_reply(
    bookkeeping_audit: Bookkeeping,
) -> None:
    mains = split(bookkeeping_audit.started.requests).mains
    summary = result_of(mains, "spawn_subagent", agent_id=HUNTER)
    assert "u1 candidate" in summary, said(
        "23 the summary holds the unit lines and the fingerprint", summary[:500]
    )
    assert FINGERPRINTS[0] in summary, said(
        "23 the summary holds the unit lines and the fingerprint", summary[:500]
    )
    assert "u2 covered" in summary, said(
        "23 the summary holds the unit lines and the fingerprint", summary[:500]
    )
    assert "/replies/hunter-1.json" in summary, said(
        "23 the summary holds the path /replies/hunter-1.json", summary[:500]
    )
    assert "The owner check applies before the update." not in summary, said(
        "23 none of the reply's text is in the summary", summary[:500]
    )
    assert len(summary) < 800, said("23 none of the reply's text is in the summary", summary[:500])


def test_24_the_node_folder_keeps_the_handles_and_one_reply_for_each_agent_with_an_id(
    bookkeeping_audit: Bookkeeping,
) -> None:
    audit = bookkeeping_audit.started
    kept = audit.node / "bookkeeping" / "replies"
    handles = read_json(audit.node / "handles.json")
    agent_ids = [r.get("agent_id") for r in audit.subagent_records.values()]
    names = sorted(p.name for p in kept.iterdir())
    assert handles.get("units"), said("24 the node folder has handles.json with units", handles)
    assert names == sorted(f"{a}.json" for a in (HUNTER, VERIFIER, FINAL)), said(
        "24 bookkeeping/replies holds one reply for each sub-agent that had an agent_id "
        "and none for the critic",
        names,
    )
    assert all(isinstance(read_json(kept / name), dict) for name in names), said(
        "24 each kept reply parses", names
    )
    assert sorted(agent_ids, key=str) == sorted([None, HUNTER, VERIFIER, FINAL], key=str), said(
        "24 the sub-agent records hold the three agent ids and the critic none", agent_ids
    )
    assert sorted(tree(audit.folder)) == OUTPUT_FILES, said(
        "24 the output folder has the five files and no handles.json", sorted(tree(audit.folder))
    )


def test_25_every_main_request_was_offered_the_bookkeeping_tools(
    bookkeeping_audit: Bookkeeping,
) -> None:
    mains = split(bookkeeping_audit.started.requests).mains
    assert bool(mains), said(
        "25 every main request was offered the bookkeeping tools: the agent mode's ten minus "
        "sort_coverage_ledger, plus the seven ledger tools, the two verifier tools and decline_gap",
        sorted(set(tool_names(mains[0]))) if mains else None,
    )
    assert all(
        set(tool_names(p)) == BOOKKEEPING_TOOLS and len(tool_names(p)) == 19 for p in mains
    ), said(
        "25 every main request was offered the bookkeeping tools: the agent mode's ten minus "
        "sort_coverage_ledger, plus the seven ledger tools, the two verifier tools and decline_gap",
        sorted(set(tool_names(mains[0]))) if mains else None,
    )


def test_26_muninn_sent_no_message_and_run_show_and_node_show_read_the_run(
    bookkeeping_audit: Bookkeeping,
) -> None:
    audit = bookkeeping_audit.started
    scratch = audit.scratch
    shown = audit.show
    rows = [ln for ln in shown.stdout.splitlines() if re.search(r"\bresearch\b.*\bdone\b", ln)]
    node_shown = scratch.run("node", "show", audit.id, "audit")
    holder = next((n for n, r in audit.subagent_records.items() if r.get("agent_id") == HUNTER), "")
    hunter_shown = scratch.run("node", "show", audit.id, "audit", "--subagent", holder)
    assert audit.muninn_messages == [], said(
        "26 muninn sent no message after the first (no correction, no open work)",
        [m[:200] for m in audit.muninn_messages],
    )
    assert shown.code == 0, said("26 run show lists 4 sub-agents", (shown.code, rows))
    assert "Sub-agents of audit" in shown.stdout, said(
        "26 run show lists 4 sub-agents", (shown.code, rows)
    )
    assert len(rows) == 4, said("26 run show lists 4 sub-agents", (shown.code, rows))
    assert shown.stdout.rstrip().endswith("# Audit report\n\nTwo units were checked."), said(
        "26 run show prints the report", shown.stdout[-200:]
    )
    assert node_shown.code == 0, said("26 node show exits 0", node_shown.code)
    assert hunter_shown.code == 0, said(
        "26 node show --subagent for the hunter prints its Agent ID line",
        (hunter_shown.code, hunter_shown.stdout[:300]),
    )
    assert f"\nAgent ID: {HUNTER}\n" in hunter_shown.stdout, said(
        "26 node show --subagent for the hunter prints its Agent ID line",
        (hunter_shown.code, hunter_shown.stdout[:300]),
    )


def test_27_the_hunting_run_succeeds_incomplete_with_three_subagents(
    hunting_audit: Started,
) -> None:
    done = hunting_audit.done
    assert done.code == 0, said(
        "27 the command exits 0 and the run is succeeded",
        (done.code, done.first_line, done.stderr[-300:]),
    )
    assert re.fullmatch(r"Run \S+: succeeded", done.first_line), said(
        "27 the command exits 0 and the run is succeeded",
        (done.code, done.first_line, done.stderr[-300:]),
    )
    saved = hunting_audit.saved
    assert (saved.get("run_status"), saved.get("incomplete_reason")) == (
        "incomplete",
        "hunting_time_over",
    ), said(
        "27 the result says incomplete for the hunting time with 3 sub-agents (hunter, "
        "candidate verifier, record verifier)",
        saved,
    )
    assert saved.get("subagents") == 3, said(
        "27 the result says incomplete for the hunting time with 3 sub-agents (hunter, "
        "candidate verifier, record verifier)",
        saved,
    )
    assert hunting_audit.passed, said("27 both validators passed", saved)


def test_28_the_second_hunter_was_refused_with_no_model_request_and_no_record(
    hunting_audit: Started,
) -> None:
    subs = split(hunting_audit.requests).subs
    mains = split(hunting_audit.requests).mains
    refusal = result_of(mains, "spawn_subagent", agent_id=LATE_HUNTER)
    records = {r.get("agent_id") for r in hunting_audit.subagent_records.values()}
    assert refusal.startswith("error"), said(
        "28 the fake model got an error tool result for the second hunter", refusal[:300]
    )
    assert f"the hunting time of {HUNTING_MINUTES:g} minutes is over" in refusal, said(
        "28 the error says the hunting time of the limit is over", refusal[:300]
    )
    assert not any(first_message(p).startswith("HUNT-SECOND") for p in subs), said(
        "28 no model request was made for the second hunter", len(subs)
    )
    assert LATE_HUNTER not in records, said(
        "28 no sub-agent record holds its agent_id", sorted(map(str, records))
    )
    assert records == {HUNTER, CANDIDATE_VERIFIER, RECORD_VERIFIER}, said(
        "28 no sub-agent record holds its agent_id", sorted(map(str, records))
    )


def test_29_the_hunted_unit_is_a_candidate_and_the_others_are_deferred_for_the_time(
    hunting_audit: Started,
) -> None:
    ids = unit_ids()
    ledger = ledger_of_run(hunting_audit)
    started = {a for r in hunting_audit.subagent_records.values() if (a := r.get("agent_id"))}
    check = check_audit_output(hunting_audit.folder, audit_scripts(), started)
    out = hunting_audit.output
    assert sorted(ledger) == sorted(ids), said(
        "29 the unit of the hunter is a candidate",
        [(ledger[c]["status"], ledger[c].get("unresolved")) for c in sorted(ledger)],
    )
    assert ledger[ids[0]]["status"] == "candidate", said(
        "29 the unit of the hunter is a candidate",
        [(ledger[c]["status"], ledger[c].get("unresolved")) for c in sorted(ledger)],
    )
    assert all(
        ledger[c]["status"] == "deferred" and "hunting_time_over" in ledger[c]["unresolved"]
        for c in ids[1:]
    ), said(
        "29 the two units that were not hunted are deferred with hunting_time_over in unresolved",
        [(ledger[c]["status"], ledger[c].get("unresolved")) for c in sorted(ledger)],
    )
    assert out is not None, said("29 the ledger passes the skill's validator", hunting_audit.saved)
    assert out.ledger is not None, said(
        "29 the ledger passes the skill's validator", hunting_audit.saved
    )
    assert out.ledger.passed, said(
        "29 the ledger passes the skill's validator", hunting_audit.saved
    )
    assert check.problems == [], said("29 the ledger passes muninn's own check", check.problems)


def test_30_result_json_and_run_show_say_the_limit_was_reached(hunting_audit: Started) -> None:
    saved = hunting_audit.saved
    shown = hunting_audit.show
    line = (
        f"Hunting time of audit node audit: limit {HUNTING_MINUTES:g} minutes, reached, "
        "2 units deferred, 1 hunter refused"
    )
    assert saved.get("hunting") == {
        "minutes": HUNTING_MINUTES,
        "reached": True,
        "deferred_units": 2,
        "refused_hunters": 1,
    }, said(
        "30 result.json has hunting with the limit, reached true, 2 deferred units and 1 "
        "refused hunter",
        saved.get("hunting"),
    )
    assert line in shown.stdout.splitlines(), said(
        "30 run show prints the line for the hunting time",
        [ln for ln in shown.stdout.splitlines() if "Hunting" in ln],
    )


def test_31_the_final_critic_did_not_run_and_muninn_sent_no_message(
    hunting_audit: Started,
) -> None:
    critics = split(hunting_audit.requests).critics
    sent = hunting_audit.muninn_messages
    assert critics == [], said("31 no sub-agent got the critic's prompt", len(critics))
    assert sent == [], said(
        "31 muninn sent no message after the first (no coverage correction, no open work)",
        [m[:200] for m in sent],
    )


def test_32_findings_hold_the_record_and_both_verifiers_have_a_record_and_a_kept_reply(
    hunting_audit: Started,
) -> None:
    ids = unit_ids()
    ledger = ledger_of_run(hunting_audit)
    records = read_json(hunting_audit.folder / "findings.json")
    source = [c for c in ledger[ids[0]]["local_checks"] if c["agent_id"] == CANDIDATE_VERIFIER]
    kept = hunting_audit.node / "bookkeeping" / "replies"
    agents = {r.get("agent_id") for r in hunting_audit.subagent_records.values()}
    names = sorted(p.name for p in kept.iterdir()) if kept.is_dir() else None
    assert records == [needs_validation_record(FINGERPRINTS[0])], said(
        "32 findings.json holds the record the candidate verifier gave", records
    )
    assert [c["method"] for c in source] == ["source"], said(
        "32 its unit has that verifier's source check", source
    )
    assert {CANDIDATE_VERIFIER, RECORD_VERIFIER} <= agents, said(
        "32 candidate-verifier-1 and record-verifier-1 each have a sub-agent record", agents
    )
    assert names == sorted(f"{a}.json" for a in (HUNTER, CANDIDATE_VERIFIER, RECORD_VERIFIER)), (
        said("32 each of them has a kept reply", names)
    )


def test_33_the_summary_of_each_verifier_tool_reached_the_fake_model(
    hunting_audit: Started,
) -> None:
    mains = split(hunting_audit.requests).mains
    candidates = result_of(mains, "verify_candidates")
    records = result_of(mains, "verify_records")
    assert candidates.startswith("verify_candidates: 1 verifier ran: 1 applied"), said(
        "33 the summary of verify_candidates says one verifier ran and its reply was applied",
        candidates[:400],
    )
    assert (
        f"{FINGERPRINTS[0]} | {CANDIDATE_VERIFIER} | needs_validation | applied | " in candidates
    ), said(
        "33 verify_candidates has one line for the target and the verifier's agent_id",
        candidates[:400],
    )
    assert records.startswith("verify_records: 1 verifier ran: 1 verified"), said(
        "33 the summary of verify_records says one verifier ran and verified", records[:400]
    )
    expected = f"{FINGERPRINTS[0]} | {RECORD_VERIFIER} | verified | verified, nothing to change | "
    assert expected in records, said(
        "33 verify_records has one line for the target and the verifier's agent_id", records[:400]
    )


def test_34_the_candidate_verifier_message_holds_what_muninn_added(
    hunting_audit: Started,
) -> None:
    subs = split(hunting_audit.requests).subs
    material = next(
        (first_message(p) for p in subs if first_message(p).startswith("VERIFY-CANDIDATE")), ""
    )
    entry = hunter_candidate(FINGERPRINTS[0])
    first_unit = unit_ids()[0]
    assert f"muninn adds the material of the candidate {FINGERPRINTS[0]}." in material, said(
        "34 the message holds the fingerprint", material[-700:]
    )
    assert f"unit {first_unit}, candidate, owner {HUNTER}" in material, said(
        "34 the message holds the unit that lists it with its owner", material[-700:]
    )
    assert f"The candidate entry in the reply of {HUNTER}" in material, said(
        "34 the message holds the hunter's candidate entry", material[-700:]
    )
    assert entry["title"] in material, said(
        "34 the entry's title and proposed_verdict are in the message", material[-700:]
    )
    assert entry["proposed_verdict"] in material, said(
        "34 the entry's title and proposed_verdict are in the message", material[-700:]
    )
