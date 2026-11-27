import re

from audit_fixtures import ROUTER_REFS, UNIT_REFS, needs_node
from closing.closing_support import (
    ATTACHED,
    CORRECTION,
    CRITIC,
    FINGERPRINTS,
    HUNTER,
    INCOMPLETE_REASON,
    MAIN_TOOLS,
    OPEN_WORK_REASON,
    OUTPUT_FILES,
    PROJECT,
    RESEARCH_PROMPT,
    SUB_TOOLS,
    TARGET,
    WORK,
    Flows,
    NoNode,
    Started,
    audit_scripts,
    digest,
    first_message,
    function_calls,
    order_of,
    said,
    split,
    tool_names,
    tool_results,
    tree,
    who,
)
from muninn.flow.audit_check import check_audit_output

pytestmark = needs_node


def test_01_run_start_exits_0_and_the_first_line_is_run_succeeded(complete_audit: Started) -> None:
    done = complete_audit.done
    assert done.code == 0, said(
        "1 run start exits 0 and the first line is 'Run <ID>: succeeded'",
        (done.code, done.first_line, done.stderr[-300:]),
    )
    assert re.fullmatch(r"Run \S+: succeeded", done.first_line), said(
        "1 run start exits 0 and the first line is 'Run <ID>: succeeded'",
        (done.code, done.first_line, done.stderr[-300:]),
    )


def test_02_the_result_is_complete_with_three_subagents_and_both_validators_passed(
    complete_audit: Started,
) -> None:
    out = complete_audit.output
    assert out is not None, said(
        "2 result is audit-output/1, complete, 3 sub-agents (two of the main agent, one critic)",
        complete_audit.saved,
    )
    assert (out.run_status, out.subagents) == ("complete", 3), said(
        "2 result is audit-output/1, complete, 3 sub-agents (two of the main agent, one critic)",
        complete_audit.saved,
    )
    assert complete_audit.passed, said("2 both validator runs passed", complete_audit.saved)


def test_03_the_output_folder_holds_the_five_files_and_muninns_own_check_accepts_it(
    complete_audit: Started,
) -> None:
    folder = complete_audit.folder
    started = {
        a for r in complete_audit.subagent_records.values() if (a := r.get("agent_id")) is not None
    }
    check = check_audit_output(folder, audit_scripts(), started)
    assert sorted(tree(folder)) == OUTPUT_FILES, said(
        "3 the output folder holds the five files and muninn's own check accepts it, "
        "with the agents that muninn started",
        (sorted(tree(folder)), check.problems),
    )
    assert check.problems == [], said(
        "3 the output folder holds the five files and muninn's own check accepts it, "
        "with the agents that muninn started",
        (sorted(tree(folder)), check.problems),
    )


def test_4a_the_first_main_request_holds_the_task_text_and_the_run_facts(
    complete_audit: Started, flows: Flows
) -> None:
    mains = split(complete_audit.requests).mains
    first = first_message(mains[0]) if mains else ""
    facts = f"- The repository name is {PROJECT}.\n- The source ref is content-sha256:"
    assert first.startswith(flows.task.rstrip()), said(
        "4a first main request: task text, run facts with the project name and a sha256 ref",
        first[-300:],
    )
    assert facts in first, said(
        "4a first main request: task text, run facts with the project name and a sha256 ref",
        first[-300:],
    )


def test_4b_every_main_request_is_offered_exactly_the_ten_tools(complete_audit: Started) -> None:
    mains = split(complete_audit.requests).mains
    assert bool(mains), said(
        "4b every main request is offered exactly the ten tools", [tool_names(p) for p in mains][:1]
    )
    assert all(
        sorted(tool_names(p)) == sorted(MAIN_TOOLS) and len(tool_names(p)) == 10 for p in mains
    ), said(
        "4b every main request is offered exactly the ten tools", [tool_names(p) for p in mains][:1]
    )


def test_4c_two_subagents_are_offered_exactly_the_three_read_tools(
    complete_audit: Started,
) -> None:
    subs = split(complete_audit.requests).subs
    firsts = [who(p) for p in subs if function_calls(p) == 0]
    assert sorted(firsts) == ["general", "research"], said(
        "4c two sub-agents (research, general), each offered exactly the three read tools",
        [tool_names(p) for p in subs],
    )
    assert all(sorted(tool_names(p)) == sorted(SUB_TOOLS) for p in subs), said(
        "4c two sub-agents (research, general), each offered exactly the three read tools",
        [tool_names(p) for p in subs],
    )


def test_4d_the_research_subagent_received_the_attached_lines_byte_for_byte(
    complete_audit: Started,
) -> None:
    research = [p for p in split(complete_audit.requests).subs if who(p) == "research"]
    lines = TARGET["api_views/users.py"].splitlines(keepends=True)[1:4]
    attached = (
        f'{RESEARCH_PROMPT}\n\n<attached path="{ATTACHED["path"]}" lines="2-4">\n'
        f"{''.join(lines)}\n</attached>"
    )
    got = first_message(research[0]) if research else None
    assert bool(research), said(
        "4d the research sub-agent received the attached lines byte for byte", got
    )
    assert got == attached, said(
        "4d the research sub-agent received the attached lines byte for byte", got
    )


def test_4e_coverage_id_and_both_validators_answered_through_the_tools(
    complete_audit: Started,
) -> None:
    mains = split(complete_audit.requests).mains
    coverage = list(tool_results(mains[-1]).values()) if mains else []
    wanted = audit_scripts().coverage_id(ROUTER_REFS)
    assert any(r.strip() == wanted for r in coverage), said(
        "4e coverage_id and both validators answered through the tools", coverage[-5:]
    )
    assert sum(r.startswith("exit code 0") for r in coverage) == 2, said(
        "4e coverage_id and both validators answered through the tools", coverage[-5:]
    )


def test_05_run_show_has_the_subagents_table_a_cost_and_the_report(
    complete_audit: Started,
) -> None:
    shown = complete_audit.show
    rows = [
        ln for ln in shown.stdout.splitlines() if re.search(r"\b(research|general)\b.*\bdone\b", ln)
    ]
    assert shown.code == 0, said("5 run show: Sub-agents table", (shown.code, shown.stdout[-200:]))
    assert "Sub-agents of audit" in shown.stdout, said(
        "5 run show: Sub-agents table", (shown.code, shown.stdout[-200:])
    )
    assert len(rows) == 3, said("5 run show: three rows, a cost", rows)
    assert "Cost: $" in shown.stdout, said("5 run show: three rows, a cost", rows)
    assert shown.stdout.rstrip().endswith("# Audit report\n\nTwo units were checked."), said(
        "5 run show: the REPORT.md text", shown.stdout[-200:]
    )


def test_13_the_third_subagent_is_the_critic(complete_audit: Started) -> None:
    node = complete_audit.node
    sub3 = complete_audit.scratch.conversation(node / "subagents" / "3")
    prompt3 = "".join(str(m["content"]) for m in sub3 if m["role"] != "system")
    critics = split(complete_audit.requests).critics
    critic_line = (
        "Coverage critic of audit node audit: 0 corrections sent, "
        "last reply named 0 missing units and 0 units to reassign"
    )
    record = complete_audit.subagent_records["3"]
    assert bool(sub3), said(
        "13 the third sub-agent is the critic: the skill section in its prompt", prompt3[:200]
    )
    assert CRITIC in prompt3, said(
        "13 the third sub-agent is the critic: the skill section in its prompt", prompt3[:200]
    )
    assert "## Coverage-critic waves" in prompt3, said(
        "13 the third sub-agent is the critic: the skill section in its prompt", prompt3[:200]
    )
    assert '<attached path="/output/architecture.md">' in prompt3, said(
        "13 the architecture file is in the critic's prompt", prompt3[:200]
    )
    assert '<attached path="/output/coverage-ledger.json">' in prompt3, said(
        "13 the ledger file is in the critic's prompt", prompt3[:200]
    )
    assert len(critics) == 1, said("13 the model asked for the critic once", len(critics))
    assert complete_audit.saved.get("coverage_critic") == {
        "corrections": 0,
        "missing_units": 0,
        "reassign_ids": 0,
    }, said("13 the result has coverage_critic with 0 corrections", complete_audit.saved)
    assert critic_line in complete_audit.show.stdout, said(
        "13 run show prints the critic line", complete_audit.show.stdout[-400:]
    )
    assert (record.get("role"), record.get("status")) == ("research", "done"), said(
        "13 the critic is a research sub-agent, done", record
    )


def test_06_node_show_subagent_prints_its_prompt_and_an_unknown_one_exits_1(
    complete_audit: Started,
) -> None:
    scratch, run_id = complete_audit.scratch, complete_audit.id
    sub2 = scratch.conversation(complete_audit.node / "subagents" / "2")
    prompt2 = str(sub2[0]["content"]).splitlines()[0]
    one = scratch.run("node", "show", run_id, "audit", "--subagent", "2")
    nine = scratch.run("node", "show", run_id, "audit", "--subagent", "9")
    assert one.code == 0, said(
        "6 node show --subagent 2 exits 0 and prints its prompt; --subagent 9 exits 1",
        (one.code, prompt2, nine.code, nine.stderr[-200:]),
    )
    assert prompt2 in one.stdout, said(
        "6 node show --subagent 2 exits 0 and prints its prompt; --subagent 9 exits 1",
        (one.code, prompt2, nine.code, nine.stderr[-200:]),
    )
    assert nine.code == 1, said(
        "6 node show --subagent 2 exits 0 and prints its prompt; --subagent 9 exits 1",
        (one.code, prompt2, nine.code, nine.stderr[-200:]),
    )


def test_6b_exactly_one_subagent_record_holds_the_agent_id_and_node_show_prints_it(
    complete_audit: Started,
) -> None:
    records = complete_audit.subagent_records
    holders = [name for name, r in records.items() if r.get("agent_id") == HUNTER]
    named = (
        complete_audit.scratch.run(
            "node", "show", complete_audit.id, "audit", "--subagent", holders[0]
        )
        if holders
        else None
    )
    with_id = sum(r.get("agent_id") is not None for r in records.values())
    assert named is not None, said(
        "6b node show --subagent prints the Agent ID line of the hunter",
        (holders, None if named is None else named.stdout[:300]),
    )
    assert named.code == 0, said(
        "6b node show --subagent prints the Agent ID line of the hunter",
        (holders, None if named is None else named.stdout[:300]),
    )
    assert f"\nAgent ID: {HUNTER}\n" in named.stdout, said(
        "6b node show --subagent prints the Agent ID line of the hunter",
        (holders, None if named is None else named.stdout[:300]),
    )
    assert with_id == 1, said("6b exactly one sub-agent record holds an agent_id", with_id)


def test_07_export_copies_the_four_files_refuses_a_second_export_and_sarif(
    complete_audit: Started,
) -> None:
    scratch, run_id = complete_audit.scratch, complete_audit.id
    dest = scratch.root / "exported"
    exported = scratch.run("run", "export", run_id, "--format", "audit", "--out", str(dest))
    same = dest.is_dir() and tree(dest) == tree(complete_audit.folder)
    before = digest(dest) if dest.is_dir() else ""
    again = scratch.run("run", "export", run_id, "--format", "audit", "--out", str(dest))
    sarif_file = scratch.root / "x.sarif"
    sarif = scratch.run("run", "export", run_id, "--format", "sarif", "--out", str(sarif_file))
    assert exported.code == 0, said("7 export: same four files and bytes", (exported.code, same))
    assert same, said("7 export: same four files and bytes", (exported.code, same))
    assert again.code == 1, said("7 a second export exits 1 and changes nothing", again.code)
    assert digest(dest) == before, said("7 a second export exits 1 and changes nothing", again.code)
    assert sarif.code == 1, said(
        "7 sarif exits 1 naming --format audit", (sarif.code, sarif.stderr[-200:])
    )
    assert "--format audit" in sarif.said, said(
        "7 sarif exits 1 naming --format audit", (sarif.code, sarif.stderr[-200:])
    )
    assert not sarif_file.exists(), said(
        "7 sarif exits 1 naming --format audit", (sarif.code, sarif.stderr[-200:])
    )


def corrections_of(audit: Started) -> list[str]:
    sent = audit.scratch.conversation(audit.node)
    return [
        str(m["content"])
        for m in sent
        if m["role"] == "muninn" and str(m["content"]).startswith(CORRECTION)
    ]


def test_09_a_refused_result_is_corrected_once_naming_run_metadata(
    corrected_audit: Started,
) -> None:
    fixes = corrections_of(corrected_audit)
    assert corrected_audit.succeeded, said(
        "9 the run succeeds; exactly one correction from muninn, naming run-metadata.json",
        (corrected_audit.done.code, corrected_audit.done.first_line, [f[:300] for f in fixes]),
    )
    assert len(fixes) == 1, said(
        "9 the run succeeds; exactly one correction from muninn, naming run-metadata.json",
        (corrected_audit.done.code, corrected_audit.done.first_line, [f[:300] for f in fixes]),
    )
    assert "run-metadata.json" in fixes[0], said(
        "9 the run succeeds; exactly one correction from muninn, naming run-metadata.json",
        (corrected_audit.done.code, corrected_audit.done.first_line, [f[:300] for f in fixes]),
    )


def test_14_a_ledger_naming_an_agent_nobody_started_is_corrected_once(
    late_agent_audit: Started,
) -> None:
    fixes = corrections_of(late_agent_audit)
    ids = sorted(str(r.get("agent_id")) for r in late_agent_audit.subagent_records.values())
    assert late_agent_audit.succeeded, said(
        "14 the run succeeds; exactly one correction",
        (late_agent_audit.done.first_line, [f[:400] for f in fixes]),
    )
    assert len(fixes) == 1, said(
        "14 the run succeeds; exactly one correction",
        (late_agent_audit.done.first_line, [f[:400] for f in fixes]),
    )
    assert f"names agent_id {HUNTER}" in fixes[0], said(
        "14 the correction names the agent hunter-1 and spawn_subagent", fixes[0][:400]
    )
    assert "spawn_subagent" in fixes[0], said(
        "14 the correction names the agent hunter-1 and spawn_subagent", fixes[0][:400]
    )
    assert ids == sorted(["None", "None", "None", HUNTER]), said(
        "14 after the correction the agent started hunter-1, and the critic has no agent_id", ids
    )


def test_10_a_cap_stops_the_run_after_one_model_call_with_no_report(capped_audit: Started) -> None:
    done = capped_audit.done
    shown = capped_audit.show
    assert done.code == 130, said("10 exit 130, 'Run <ID>: stopped'", (done.code, done.first_line))
    assert re.fullmatch(r"Run \S+: stopped", done.first_line), said(
        "10 exit 130, 'Run <ID>: stopped'", (done.code, done.first_line)
    )
    assert done.calls == 1, said("10 one model call only", done.calls)
    assert "Report of audit node" not in shown.stdout, said(
        "10 no report in run show", shown.stdout[-300:]
    )


def test_11_an_incomplete_audit_succeeds_and_run_show_says_why(incomplete_audit: Started) -> None:
    first = incomplete_audit.show.first_line
    assert incomplete_audit.succeeded, said(
        "11 the run succeeds; run show's first line says incomplete with the reason",
        (incomplete_audit.done.code, incomplete_audit.done.first_line, first),
    )
    assert first == f"Audit node audit ended incomplete: {INCOMPLETE_REASON}", said(
        "11 the run succeeds; run show's first line says incomplete with the reason",
        (incomplete_audit.done.code, incomplete_audit.done.first_line, first),
    )


def test_15_muninn_sends_one_work_message_naming_the_open_work_before_the_critic(
    open_work_audit: Started,
) -> None:
    sent = open_work_audit.muninn_messages
    order = order_of(open_work_audit.requests)
    units = [audit_scripts().coverage_id(r) for r in UNIT_REFS[:2]]
    assert open_work_audit.succeeded, said(
        "15 the run succeeds; muninn sends exactly one work message",
        (open_work_audit.done.first_line, [m[:300] for m in sent]),
    )
    assert len(sent) == 1, said(
        "15 the run succeeds; muninn sends exactly one work message",
        (open_work_audit.done.first_line, [m[:300] for m in sent]),
    )
    assert sent[0].startswith(WORK), said(
        "15 the run succeeds; muninn sends exactly one work message",
        (open_work_audit.done.first_line, [m[:300] for m in sent]),
    )
    assert f"- {units[0]}: in_progress, agent {HUNTER}" in sent[0], said(
        "15 the work message names the unit in progress with its agent", sent[0][:400]
    )
    assert f"- {FINGERPRINTS[0]} (unit {units[1]})" in sent[0], said(
        "15 the work message names the fingerprint with no record", sent[0][:400]
    )
    assert "This is work round 1." in sent[0], said(
        "15 the work message says work round 1", sent[0]
    )
    assert order.count("critic") == 1, said("15 the critic is asked once", order)
    assert order.count("work") == 1, said("15 the critic is asked once", order)
    assert order.index("work") < order.index("critic"), said(
        "15 the critic is asked after the agent answered the work message", order
    )


def test_16_the_result_keeps_incomplete_and_holds_open_work_and_the_critic(
    open_work_audit: Started,
) -> None:
    saved = open_work_audit.saved
    show = open_work_audit.show
    lines = show.stdout.splitlines()
    work_line = "Open work of audit node audit: 1 work round sent, nothing open at the end"
    critic_line = "Coverage critic of audit node audit: 0 corrections sent"
    at = [
        next((n for n, line in enumerate(lines) if line.startswith(start)), -1)
        for start in (work_line, critic_line)
    ]
    assert (saved.get("run_status"), saved.get("incomplete_reason")) == (
        "incomplete",
        OPEN_WORK_REASON,
    ), said("16 the result keeps incomplete with the agent's reason", saved)
    assert saved.get("open_work") == {
        "rounds": 1,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": [],
        "stale_report": False,
    }, said("16 the result holds open_work with 1 round and nothing open", saved.get("open_work"))
    assert saved.get("coverage_critic") == {
        "corrections": 0,
        "missing_units": 0,
        "reassign_ids": 0,
    }, said("16 the result holds coverage_critic", saved.get("coverage_critic"))
    assert show.first_line == f"Audit node audit ended incomplete: {OPEN_WORK_REASON}", said(
        "16 run show says incomplete on its first line", show.first_line
    )
    assert 0 <= at[0] < at[1], said(
        "16 run show prints the open-work line before the critic line", at
    )


def test_17_a_report_older_than_the_records_gets_a_second_work_message(
    stale_report_audit: Started,
) -> None:
    sent = stale_report_audit.muninn_messages
    order = order_of(stale_report_audit.requests)
    stale_line = (
        "- /output/REPORT.md was written before the records or the state of a unit last changed."
    )
    report_step = (
        "- Bring REPORT.md, FINDINGS-DETAIL.md and NEEDS-VALIDATION.md in /output in line with "
        "the final records and ledger, as the skill's Phase 6 says."
    )
    assert stale_report_audit.succeeded, said(
        "17 the run succeeds; muninn sends two work messages",
        (stale_report_audit.done.first_line, [m[:400] for m in sent]),
    )
    assert len(sent) == 2, said(
        "17 the run succeeds; muninn sends two work messages",
        (stale_report_audit.done.first_line, [m[:400] for m in sent]),
    )
    assert stale_line not in sent[0], said(
        "17 only the second message says the report is older than the records",
        [m[:400] for m in sent],
    )
    assert stale_line in sent[1], said(
        "17 only the second message says the report is older than the records",
        [m[:400] for m in sent],
    )
    assert report_step in sent[1], said("17 the second message holds the reports step", sent[1])
    assert "Units with no result" not in sent[1], said(
        "17 the second message holds no unit or fingerprint", sent[1]
    )
    assert "Fingerprints with no record" not in sent[1], said(
        "17 the second message holds no unit or fingerprint", sent[1]
    )
    assert "This is work round 2." in sent[1], said("17 the second message says round 2", sent[1])
    assert order.count("critic") == 1, said("17 the critic is asked once", order)
    assert order.count("work") == 2, said("17 the critic is asked once", order)
    last_work = max(n for n, kind in enumerate(order) if kind == "work")
    assert last_work < order.index("critic"), said("17 the critic is asked after both", order)


def test_18_the_result_holds_two_rounds_and_the_report_is_the_rewritten_one(
    stale_report_audit: Started,
) -> None:
    report = (stale_report_audit.folder / "REPORT.md").read_text(encoding="utf-8")
    show = stale_report_audit.show
    assert stale_report_audit.saved.get("open_work") == {
        "rounds": 2,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": [],
        "stale_report": False,
    }, said(
        "18 the result holds open_work with 2 rounds, nothing open and no stale report",
        stale_report_audit.saved.get("open_work"),
    )
    assert report.endswith("One lead needs validation.\n"), said(
        "18 the report in the output folder is the rewritten one", report[-200:]
    )
    assert (
        "Open work of audit node audit: 2 work rounds sent, nothing open at the end" in show.stdout
    ), said("18 run show prints the open-work line", show.stdout[-300:])


def test_12_without_node_the_command_exits_1_names_node_and_records_nothing(
    without_node: NoNode,
) -> None:
    done = without_node.done
    assert done.code == 1, said(
        "12 exit 1, the message names Node.js", (done.code, done.said[:300])
    )
    assert "Node.js" in done.said, said(
        "12 exit 1, the message names Node.js", (done.code, done.said[:300])
    )
    assert without_node.requests == 0, said("12 no model request", without_node.requests)
    assert without_node.runs_after == without_node.runs_before, said(
        "12 no run recorded", (without_node.runs_before, without_node.runs_after)
    )
