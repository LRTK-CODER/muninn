import functools
import itertools
import json
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from test_running_audit_nodes import (
    FINGERPRINTS,
    UNIT_IDS,
    Env,
    Turn,
    calls,
    hunting,
    ledger_of_run,
    seeded_three,
    spawn,
    stops_open,
    tool_outputs,
)
from test_running_audit_nodes import env as running_env  # noqa: F401

from audit_fixtures import (
    candidate_verdict,
    confirmed_record,
    hunter_candidate,
    hunter_entry,
    hunter_reply,
    needs_validation_record,
    rejected_record,
)
from fakes import text
from muninn.core.audit import is_agent_id
from muninn.core.errors import ModelCallError
from muninn.core.models import NodeStatus, Run, RunStatus
from muninn.flow import audit_check
from muninn.flow.audit import _Subagents
from muninn.flow.audit_check import read_open_work
from muninn.flow.ledger_tools import MAX_REPORTED_CHARACTERS
from muninn.flow.replies import Replies
from muninn.flow.verifiers import Kind, Outcome, Verifiers, summary

FIRST, SECOND, THIRD = FINGERPRINTS
VERIFY = "VERIFY this candidate"
VERIFY_RECORD = "VERIFY RECORD"
CONCLUSION = "VERIFIER-CONCLUSION"
TITLE = "VERIFIER-TITLE"
THREE_CLAIMS = {0: (FIRST,), 1: (SECOND,), 2: (THIRD,)}


@pytest.fixture
def env(running_env: Env) -> Env:  # noqa: F811
    return running_env


type Answer = Callable[[Sequence[BaseMessage], str], AIMessage]


def hunter_json(
    agent: str, claims: Mapping[int, tuple[str, ...]], *, entries_of_candidates: bool = True
) -> str:
    entries = [
        hunter_entry(UNIT_IDS[index], "candidate", fingerprints, agent_id=agent)
        for index, fingerprints in claims.items()
    ]
    candidates = [
        hunter_candidate(fingerprint)
        for fingerprints in claims.values()
        for fingerprint in fingerprints
        if entries_of_candidates
    ]
    return json.dumps(hunter_reply(entries, candidates))


def verdict_record(fingerprint: str) -> dict[str, Any]:
    return {**needs_validation_record(fingerprint), "title": TITLE, "description": CONCLUSION}


def verdict_text(fingerprint: str, decision: str = "needs_validation") -> str:
    return json.dumps(candidate_verdict(decision, verdict_record(fingerprint)))


def says_verdict(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
    return text(verdict_text(fingerprint))


def record_of(messages: Sequence[BaseMessage]) -> str:
    found = re.search(r"the record (\S+) of findings.json", messages[1].text)
    assert found is not None, messages[1].text
    return found.group(1)


def says_verified(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
    return text(json.dumps({"decision": "verified", "fingerprint": fingerprint}))


def candidate_of(messages: Sequence[BaseMessage]) -> str:
    found = re.search(r"the candidate (\S+)\.", messages[1].text)
    assert found is not None, messages[1].text
    return found.group(1)


def scripted(
    env: Env,
    claims: Mapping[int, tuple[str, ...]] = THREE_CLAIMS,
    verifier: Answer = says_verdict,
    *,
    entries_of_candidates: bool = True,
    record_verifier: Answer = says_verified,
) -> None:
    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        first = messages[1].text.splitlines()[0]
        if first.startswith("HUNT"):
            return text(
                hunter_json("hunter-1", claims, entries_of_candidates=entries_of_candidates)
            )
        if first.startswith(VERIFY_RECORD):
            return record_verifier(messages, record_of(messages))
        if first.startswith(VERIFY):
            return verifier(messages, candidate_of(messages))
        return text("noted")

    env.script.sub = answer


def hunted() -> list[Turn]:
    return [seeded_three, hunting("hunter-1", "0,1,2", ["u1", "u2", "u3"])]


def verify(**arguments: Any) -> Turn:
    return lambda messages: calls(
        ("verify_candidates", {"prompt": f"{VERIFY}\nCheck the claim.", **arguments})
    )


def verify_records(**arguments: Any) -> Turn:
    return lambda messages: calls(
        ("verify_records", {"prompt": f"{VERIFY_RECORD}\nCheck the record.", **arguments})
    )


def recorded() -> list[Turn]:
    return [
        *hunted(),
        put_records(
            needs_validation_record(FIRST),
            needs_validation_record(SECOND),
            rejected_record(THIRD),
        ),
    ]


def record_verifiers(env: Env) -> dict[str, str]:
    return {
        record_of(request.messages): request.messages[1].text
        for request in env.requests("research")
        if request.messages[1].text.startswith(VERIFY_RECORD)
    }


def put_records(*records: dict[str, Any]) -> Turn:
    return lambda messages: calls(*[("put_record", {"record": record}) for record in records])


def start(env: Env, *turns: Turn, **options: Any) -> Run:
    env.script.main = [*turns, stops_open]
    return env.start(bookkeeping="muninn", **options)


def reply_to(env: Env, call_number: int) -> str:
    return tool_outputs(env.requests("main")[call_number].messages)[-1].text


def records_of(env: Env, run: Run) -> dict[str, dict[str, Any]]:
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    found = json.loads((output / "findings.json").read_text(encoding="utf-8"))
    return {record["fingerprint"]: record for record in found}


def verifier_messages(env: Env) -> dict[str, str]:
    return {
        candidate_of(request.messages): request.messages[1].text
        for request in env.requests("general")
    }


def summary_lines(reply: str) -> dict[str, list[str]]:
    return {
        line.split(" | ")[0]: line.split(" | ") for line in reply.splitlines()[1:] if " | " in line
    }


def test_the_tools_start_the_verifiers_of_the_candidates_with_no_record_and_close_the_gate_set(
    env: Env,
) -> None:
    scripted(env)

    run = start(env, *hunted(), put_records(needs_validation_record(SECOND)), verify())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = reply_to(env, 4)
    assert reply.splitlines()[0] == "verify_candidates: 2 verifiers ran: 2 applied"
    assert list(summary_lines(reply)) == [FIRST, THIRD]
    assert sorted(verifier_messages(env)) == [FIRST, THIRD]
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    assert read_open_work(output).fingerprints == ()
    assert sorted(records_of(env, run)) == sorted(FINGERPRINTS)


def test_a_reply_with_the_targets_fingerprint_is_saved_with_a_source_check_on_each_unit(
    env: Env,
) -> None:
    scripted(env)

    run = start(env, *hunted(), verify())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    records = records_of(env, run)
    assert {
        fingerprint: record["title"] for fingerprint, record in records.items()
    } == dict.fromkeys(FINGERPRINTS, TITLE)
    assert {record["verdict"] for record in records.values()} == {"needs_validation"}
    ledger = ledger_of_run(env, run)
    for index, fingerprint in enumerate(FINGERPRINTS):
        checks = ledger[UNIT_IDS[index]]["local_checks"]
        [mine] = [check for check in checks if check["agent_id"].startswith("candidate-verifier-")]
        assert mine["result"] == f"needs_validation: {CONCLUSION}"
        assert mine["agent_id"] == f"candidate-verifier-{index + 1}"
        assert fingerprint in ledger[UNIT_IDS[index]]["result_fingerprints"]
    lines = summary_lines(reply_to(env, 3))
    assert lines[FIRST] == [
        FIRST,
        "candidate-verifier-1",
        "needs_validation",
        "applied",
        "/replies/candidate-verifier-1.json",
    ]
    kept = env.store.node_bookkeeping(run.id, "audit") / "replies" / "candidate-verifier-1.json"
    assert json.loads(kept.read_text(encoding="utf-8"))["record"]["fingerprint"] == FIRST


def test_fingerprints_given_are_verified_also_when_a_record_exists(env: Env) -> None:
    scripted(env)

    run = start(
        env,
        *hunted(),
        put_records(needs_validation_record(SECOND)),
        verify(fingerprints=[SECOND]),
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert list(summary_lines(reply_to(env, 4))) == [SECOND]
    assert records_of(env, run)[SECOND]["title"] == TITLE
    assert sorted(verifier_messages(env)) == [SECOND]


def test_a_fingerprint_no_unit_lists_refuses_the_call_and_starts_no_verifier(env: Env) -> None:
    scripted(env)

    run = start(
        env, *hunted(), verify(fingerprints=[FIRST, "src-nowhere"]), verify(fingerprints=[FIRST])
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    refused = reply_to(env, 3)
    assert refused.startswith("error:")
    assert "src-nowhere" in refused
    assert [(sub.role, sub.agent_id) for sub in env.store.list_subagents(run.id, "audit")][1:] == [
        ("general", "candidate-verifier-1")
    ]


def test_a_fingerprint_that_only_an_archived_attempt_lists_is_verified(env: Env) -> None:
    scripted(env)
    archive: Turn = lambda messages: calls(  # noqa: E731
        ("reassign_unit", {"unit": "u1", "reason": "the unit needs another look"})
    )

    run = start(env, *hunted(), archive, verify(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert list(summary_lines(reply_to(env, 4))) == [FIRST]
    assert "archived attempt" in verifier_messages(env)[FIRST]
    assert records_of(env, run)[FIRST]["title"] == TITLE


def test_each_verifier_is_a_general_agent_with_the_next_free_candidate_verifier_id(
    env: Env,
) -> None:
    scripted(env)
    taken: Turn = lambda messages: calls(  # noqa: E731
        spawn("NOTE", role="general", agent_id="candidate-verifier-2")
    )

    run = start(env, *hunted(), taken, verify())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    lines = summary_lines(reply_to(env, 4))
    assert [lines[fingerprint][1] for fingerprint in FINGERPRINTS] == [
        "candidate-verifier-1",
        "candidate-verifier-3",
        "candidate-verifier-4",
    ]
    made = {sub.agent_id: sub.role for sub in env.store.list_subagents(run.id, "audit")}
    assert made["candidate-verifier-3"] == "general"
    assert made["candidate-verifier-4"] == "general"


def test_the_message_of_a_verifier_is_the_prompt_the_attachments_and_its_candidates_material(
    env: Env,
) -> None:
    scripted(env)
    attachment = {"path": "/target/app.py"}

    run = start(env, *hunted(), verify(attachments=[attachment]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    messages = verifier_messages(env)
    for fingerprint, message in messages.items():
        assert message.startswith(f"{VERIFY}\nCheck the claim.")
        assert "SELECT 1" in message
        assert "The owner check applies before the update." in message
        assert "src/router.ts" in message
        assert "hunter-1" in message
        assert hunter_candidate(fingerprint)["title"] in message
    assert messages[FIRST].count("SELECT 1") == 1
    first_attached = messages[FIRST].split("\n\nmuninn adds")[0]
    assert all(
        message.split("\n\nmuninn adds")[0] == first_attached for message in messages.values()
    )
    assert THIRD not in messages[FIRST]


def test_a_bad_attachment_starts_no_verifier(env: Env) -> None:
    scripted(env)

    run = start(env, *hunted(), verify(attachments=[{"path": "/target/nope.py"}]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert reply_to(env, 3).startswith("error: no sub-agent started:")
    assert env.requests("general") == []


def test_a_verifier_gets_the_material_of_the_hunter_and_no_record_and_no_other_verdict(
    env: Env,
) -> None:
    scripted(env)

    run = start(
        env,
        *hunted(),
        verify(),
        put_records({**needs_validation_record(FIRST), "title": "RECORD-ONLY-TITLE"}),
        verify(fingerprints=[FIRST]),
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [*_, again] = env.requests("general")
    message = again.messages[1].text
    assert "The owner check applies before the update." in message
    assert hunter_candidate(FIRST)["title"] in message
    assert "RECORD-ONLY-TITLE" not in message
    assert CONCLUSION not in message


def test_a_candidate_with_no_entry_in_its_hunters_reply_says_so(env: Env) -> None:
    scripted(env, entries_of_candidates=False)

    run = start(env, *hunted(), verify())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    for message in verifier_messages(env).values():
        assert "no entry for this candidate" in message
        assert "hunter-1" in message


def replies_by_send_back(*replies: str) -> Answer:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        sent_back = sum(isinstance(message, HumanMessage) for message in messages) - 1
        return text(replies[min(sent_back, len(replies) - 1)])

    return answer


def test_a_reply_that_is_not_json_goes_back_to_the_same_verifier_and_a_fix_is_applied(
    env: Env,
) -> None:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        return replies_by_send_back("I think it is real.", verdict_text(fingerprint))(
            messages, fingerprint
        )

    scripted(env, verifier=answer)

    run = start(env, *hunted(), verify(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [mine] = [
        sub
        for sub in env.store.list_subagents(run.id, "audit")
        if (sub.agent_id or "").startswith("candidate-verifier")
    ]
    assert (mine.send_backs, mine.model_calls) == (1, 2)
    assert records_of(env, run)[FIRST]["title"] == TITLE
    assert "applied" in reply_to(env, 3)


def test_a_reply_that_stays_prose_after_two_send_backs_is_not_applied(env: Env) -> None:
    scripted(env, verifier=replies_by_send_back("Looks real to me."))

    run = start(env, *hunted(), verify(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [mine] = [
        sub
        for sub in env.store.list_subagents(run.id, "audit")
        if (sub.agent_id or "").startswith("candidate-verifier")
    ]
    assert mine.send_backs == 2
    reply = reply_to(env, 3)
    assert reply.splitlines()[0] == "verify_candidates: 1 verifier ran: 1 unreadable"
    assert "not applied, unreadable: the reply is not one JSON value" in reply
    assert "/replies/candidate-verifier-1.md" in reply
    assert FIRST not in records_of(env, run)
    assert f"call verify_candidates again with only: {FIRST}" in reply


def test_a_reply_with_another_fingerprint_is_not_applied_and_the_summary_says_so(
    env: Env,
) -> None:
    def other(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        return text(verdict_text(THIRD if fingerprint == FIRST else fingerprint))

    scripted(env, verifier=other)

    run = start(env, *hunted(), verify(fingerprints=[FIRST, SECOND]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = reply_to(env, 3)
    assert (
        reply.splitlines()[0]
        == "verify_candidates: 2 verifiers ran: 1 applied, 1 other fingerprint"
    )
    lines = summary_lines(reply)
    assert f"not applied, the reply is about {THIRD}" in lines[FIRST][3]
    assert lines[FIRST][2] == "needs_validation"
    assert lines[SECOND][3] == "applied"
    assert sorted(records_of(env, run)) == [SECOND]


def test_a_reply_the_validator_refuses_and_a_reply_that_reads_as_nothing_are_not_applied(
    env: Env,
) -> None:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        if fingerprint == FIRST:
            return text(json.dumps(candidate_verdict("confirmed", confirmed_record(FIRST))))
        if fingerprint == SECOND:
            return text(json.dumps({"verdict": "looks fine"}))
        return text(json.dumps(candidate_verdict("rejected", rejected_record(THIRD))))

    scripted(env, verifier=answer)

    run = start(env, *hunted(), verify())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = reply_to(env, 3)
    assert reply.splitlines()[0] == (
        "verify_candidates: 3 verifiers ran: 1 applied, 1 refused, 1 unreadable"
    )
    lines = summary_lines(reply)
    assert lines[FIRST][3].startswith("not applied, refused:")
    assert "confirmed" in lines[FIRST][3]
    assert lines[SECOND][3].startswith("not applied, unreadable:")
    assert "does not read as a candidate verifier's" in lines[SECOND][3]
    assert lines[THIRD][3] == "applied"
    assert sorted(records_of(env, run)) == [THIRD]
    assert f"call verify_candidates again with only: {FIRST}, {SECOND}" in reply


def test_a_call_with_no_target_says_so_and_starts_nothing(env: Env) -> None:
    scripted(env)

    run = start(
        env,
        *hunted(),
        verify(),
        verify(),
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert "no fingerprint that a unit lists is without a record" in reply_to(env, 4)
    assert len(env.requests("general")) == 3


def test_the_verifiers_of_one_call_run_at_the_same_time(env: Env) -> None:
    together = threading.Barrier(3, timeout=5)

    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        together.wait()
        return says_verdict(messages, fingerprint)

    scripted(env, verifier=answer)

    run = start(env, *hunted(), verify(), max_subagents=4)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert sorted(records_of(env, run)) == sorted(FINGERPRINTS)


def test_no_more_verifiers_run_at_once_than_the_limit_of_sub_agents(env: Env) -> None:
    extra = {0: (FIRST, "src-extra-one"), 1: (SECOND,), 2: (THIRD,)}
    lock = threading.Lock()
    running = [0]
    peak = [0]
    pair = threading.Barrier(2, timeout=5)

    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        pair.wait()
        time.sleep(0.05)
        with lock:
            running[0] -= 1
        return says_verdict(messages, fingerprint)

    scripted(env, extra, answer)

    run = start(env, *hunted(), verify(), max_subagents=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert peak[0] == 2
    assert len(records_of(env, run)) == 4


def test_a_verifier_that_fails_does_not_stop_the_others(env: Env) -> None:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        if fingerprint == SECOND:
            raise ModelCallError("API call failed: the model is overloaded\nsecond line")
        return says_verdict(messages, fingerprint)

    scripted(env, verifier=answer)

    run = start(env, *hunted(), verify())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = reply_to(env, 3)
    assert reply.splitlines()[0] == "verify_candidates: 3 verifiers ran: 2 applied, 1 failed"
    lines = summary_lines(reply)
    assert (
        lines[SECOND][3] == "failed: the sub-agent failed: API call failed: the model is overloaded"
    )
    assert lines[SECOND][2] == "no decision"
    assert lines[SECOND][4] == "no reply kept"
    assert sorted(records_of(env, run)) == [FIRST, THIRD]
    assert f"call verify_candidates again with only: {SECOND}" in reply


def test_a_budget_reached_inside_a_verifier_stops_the_node_after_the_others_ended(
    env: Env,
) -> None:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        if len(tool_outputs(messages)) < 3:
            return calls(("read_file", {"path": "/target/app.py"}))
        return says_verdict(messages, fingerprint)

    scripted(env, verifier=answer)
    before = set(threading.enumerate())

    run = start(env, *hunted(), verify(), budget=1.0)

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason is not None
    assert run.stop_reason.startswith("budget of $1.00 reached")
    assert env.node(run).status is NodeStatus.FAILED
    time.sleep(0.2)
    assert [thread for thread in threading.enumerate() if thread not in before] == []


def test_the_summary_is_cut_to_the_limit_of_the_other_ledger_tools_and_keeps_its_notes() -> None:
    outcomes = [
        Outcome(
            f"src-finding-{number:04}",
            f"candidate-verifier-{number}",
            Kind.APPLIED if number % 2 else Kind.REFUSED,
            "needs_validation",
            "x" * 100 if number % 2 == 0 else None,
            f"/replies/candidate-verifier-{number}.json",
        )
        for number in range(1, 400)
    ]

    shown = summary("verify_candidates", outcomes, ["a note"])

    assert len(shown) <= MAX_REPORTED_CHARACTERS
    lines = shown.splitlines()
    assert lines[0].startswith("verify_candidates: 399 verifiers ran: 200 applied, 199 refused")
    assert any(re.fullmatch(r"left out, no action needed: \d+ applied", line) for line in lines)
    assert lines[-1] == "muninn: a note"
    assert lines[1].startswith("src-finding-0002 | ")


def test_a_line_of_the_summary_holds_the_fingerprint_the_agent_the_decision_and_the_path() -> None:
    outcomes = [
        Outcome(name, f"candidate-verifier-{number}", Kind.APPLIED, "rejected")
        for number, name in enumerate(["src-a", "src-b"], 1)
    ]

    shown = summary("verify_candidates", outcomes)

    assert shown.splitlines() == [
        "verify_candidates: 2 verifiers ran: 2 applied",
        "src-a | candidate-verifier-1 | rejected | applied | no reply kept",
        "src-b | candidate-verifier-2 | rejected | applied | no reply kept",
    ]


def test_verify_records_starts_a_research_verifier_for_each_record_still_to_validate(
    env: Env,
) -> None:
    scripted(env)

    run = start(env, *recorded(), verify_records(attachments=[{"path": "/target/app.py"}]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = reply_to(env, 4)
    assert reply.splitlines()[0] == "verify_records: 2 verifiers ran: 2 verified"
    assert list(summary_lines(reply)) == [FIRST, SECOND]
    messages = record_verifiers(env)
    assert sorted(messages) == [FIRST, SECOND]
    for fingerprint, message in messages.items():
        assert message.startswith(f"{VERIFY_RECORD}\nCheck the record.")
        assert "SELECT 1" in message
        assert needs_validation_record(fingerprint)["claimed_root_cause"] in message
    made = {sub.agent_id: sub.role for sub in env.store.list_subagents(run.id, "audit")}
    assert made["record-verifier-1"] == made["record-verifier-2"] == "research"
    assert [summary_lines(reply)[name][1] for name in (FIRST, SECOND)] == [
        "record-verifier-1",
        "record-verifier-2",
    ]


def test_a_confirmed_record_is_a_target_of_verify_records(env: Env) -> None:
    scripted(env)

    def plant(messages: Sequence[BaseMessage]) -> AIMessage:
        (env.running_output() / "findings.json").write_text(
            json.dumps([confirmed_record(FIRST), rejected_record(THIRD)]), encoding="utf-8"
        )
        return calls(("ledger_overview", {}))

    start(env, *hunted(), plant, verify_records())

    assert sorted(record_verifiers(env)) == [FIRST]


def test_fingerprints_given_to_verify_records_name_records_also_a_rejected_one(
    env: Env,
) -> None:
    scripted(env)

    run = start(
        env,
        *recorded(),
        verify_records(fingerprints=[THIRD]),
        verify_records(fingerprints=[FIRST, "src-no-record"]),
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert list(summary_lines(reply_to(env, 4))) == [THIRD]
    refused = reply_to(env, 5)
    assert refused.startswith("error:")
    assert "src-no-record" in refused
    assert sorted(record_verifiers(env)) == [THIRD]


def test_a_verified_reply_changes_nothing_and_the_summary_says_verified(env: Env) -> None:
    scripted(env)
    before: list[str] = []

    def keep(messages: Sequence[BaseMessage]) -> AIMessage:
        before.append((env.running_output() / "findings.json").read_text(encoding="utf-8"))
        return calls(("ledger_overview", {}))

    run = start(env, *recorded(), keep, verify_records(), keep)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(before) == 2
    assert before[0] == before[1]
    lines = summary_lines(reply_to(env, 5))
    assert lines[FIRST] == [
        FIRST,
        "record-verifier-1",
        "verified",
        "verified, nothing to change",
        "/replies/record-verifier-1.json",
    ]


def replacing(fingerprint: str, reason: str = "The title is wrong.") -> AIMessage:
    replacement = {**needs_validation_record(fingerprint), "title": "REPLACED-TITLE"}
    return text(json.dumps({"decision": "replace", "reason": reason, "record": replacement}))


def test_a_replacement_is_not_applied_and_the_summary_says_how_to_go_on(env: Env) -> None:
    long_reason = "The title is wrong. " + "It does not say what the record means. " * 30

    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        return (
            replacing(fingerprint, long_reason)
            if fingerprint == FIRST
            else says_verified(messages, fingerprint)
        )

    scripted(env, record_verifier=answer)
    apply: Turn = lambda messages: calls(  # noqa: E731
        ("apply_reply", {"agent_id": "record-verifier-1"})
    )

    run = start(env, *recorded(), verify_records(), apply)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = reply_to(env, 4)
    assert reply.splitlines()[0] == "verify_records: 2 verifiers ran: 1 verified, 1 replacement"
    line = summary_lines(reply)[FIRST]
    assert line[2] == "replace"
    assert line[3].startswith("not applied, replacement: The title is wrong. It does not")
    assert len(line[3]) <= len("not applied, replacement: ") + 300
    assert line[4] == "/replies/record-verifier-1.json"
    assert "apply_reply" in reply
    assert "fresh verifier" in reply
    assert records_of(env, run)[FIRST]["title"] == "REPLACED-TITLE"
    assert records_of(env, run)[SECOND]["title"] != "REPLACED-TITLE"


def test_a_replacement_stays_unapplied_until_the_main_agent_applies_it(env: Env) -> None:
    scripted(env, record_verifier=lambda messages, fingerprint: replacing(fingerprint))

    run = start(env, *recorded(), verify_records())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert "2 replacement" in reply_to(env, 4)
    assert {record["title"] for record in records_of(env, run).values()} == {
        needs_validation_record(FIRST)["title"],
        rejected_record(THIRD)["title"],
    }


def test_a_record_verifier_reply_about_another_fingerprint_or_of_another_kind_is_not_applied(
    env: Env,
) -> None:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        if fingerprint == FIRST:
            return replacing(THIRD)
        return says_verdict(messages, fingerprint)

    scripted(env, record_verifier=answer)

    run = start(env, *recorded(), verify_records())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = reply_to(env, 4)
    assert reply.splitlines()[0] == (
        "verify_records: 2 verifiers ran: 1 other fingerprint, 1 unreadable"
    )
    lines = summary_lines(reply)
    assert f"not applied, the reply is about {THIRD}" in lines[FIRST][3]
    assert "does not read as a record verifier's" in lines[SECOND][3]
    assert records_of(env, run)[FIRST]["title"] == needs_validation_record(FIRST)["title"]


def test_a_record_verifier_reply_must_be_one_json_value_from_the_first_reply(env: Env) -> None:
    scripted(
        env,
        record_verifier=lambda messages, fingerprint: text(
            says_verified(messages, fingerprint).text
            if len([m for m in messages if isinstance(m, HumanMessage)]) > 1
            else "It holds up."
        ),
    )

    run = start(env, *recorded(), verify_records(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [mine] = [
        sub
        for sub in env.store.list_subagents(run.id, "audit")
        if (sub.agent_id or "").startswith("record-verifier")
    ]
    assert mine.send_backs == 1
    assert "verified, nothing to change" in reply_to(env, 4)


def test_verify_records_with_no_record_to_validate_says_so_and_starts_nothing(env: Env) -> None:
    scripted(env)

    run = start(env, *hunted(), verify_records())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert "no record has the verdict needs_validation or confirmed" in reply_to(env, 3)
    assert record_verifiers(env) == {}


def test_the_record_verifiers_run_together_and_one_that_fails_does_not_stop_the_others(
    env: Env,
) -> None:
    together = threading.Barrier(2, timeout=5)

    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        together.wait()
        if fingerprint == SECOND:
            raise ModelCallError("API call failed: overloaded")
        return says_verified(messages, fingerprint)

    scripted(env, record_verifier=answer)

    run = start(env, *recorded(), verify_records(), max_subagents=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = reply_to(env, 4)
    assert reply.splitlines()[0] == "verify_records: 2 verifiers ran: 1 verified, 1 failed"
    assert f"call verify_records again with only: {SECOND}" in reply


def test_the_main_agent_is_told_what_the_two_tools_do(env: Env) -> None:
    env.script.main = [lambda messages: calls(("ledger_overview", {}))]
    env.start(bookkeeping="muninn")
    [kept] = [m for m in env.requests("main")[0].messages if isinstance(m, SystemMessage)]

    for phrase in (
        "verify_candidates",
        "verify_records",
        "candidate-verifier-<n>",
        "record-verifier-<n>",
        "one summary",
        "decides no verdict",
    ):
        assert phrase in kept.text, phrase
    assert "spawn_subagent" in kept.text


def test_two_calls_of_a_verifier_tool_in_one_reply_get_verifiers_with_their_own_ids(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    second_entered = threading.Event()
    entries = itertools.count(1)
    original = _Subagents.start_verifier
    original_call = Verifiers.verify_candidates

    @functools.wraps(original_call)
    def counted(self: Verifiers, *args: Any, **kwargs: Any) -> str:
        if next(entries) == 2:
            second_entered.set()
        return original_call(self, *args, **kwargs)

    def start_after_both_calls_entered(
        self: _Subagents, role: Any, message: str, agent_id: str, check: Any
    ) -> Any:
        assert second_entered.wait(5), "the second call did not enter"
        return original(self, role, message, agent_id, check)

    monkeypatch.setattr(Verifiers, "verify_candidates", counted)
    monkeypatch.setattr(_Subagents, "start_verifier", start_after_both_calls_entered)
    scripted(env)
    both: Turn = lambda messages: calls(  # noqa: E731
        ("verify_candidates", {"prompt": f"{VERIFY}\nCheck.", "fingerprints": [FIRST]}),
        ("verify_candidates", {"prompt": f"{VERIFY}\nCheck.", "fingerprints": [SECOND]}),
    )

    run = start(env, *hunted(), both, max_subagents=4)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    replies = tool_outputs(env.requests("main")[3].messages)[-2:]
    assert all("1 applied" in reply.text for reply in replies), [r.text for r in replies]
    assert not any("failed" in reply.text for reply in replies)
    made = sorted(
        sub.agent_id or ""
        for sub in env.store.list_subagents(run.id, "audit")
        if (sub.agent_id or "").startswith("candidate-verifier")
    )
    assert made == ["candidate-verifier-1", "candidate-verifier-2"]
    assert sorted(records_of(env, run)) == [FIRST, SECOND]


def test_an_agent_id_muninn_picked_for_a_verifier_is_refused_to_a_sub_agent_started_by_hand(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    picked = threading.Event()
    refused = threading.Event()
    start_verifier = _Subagents.start_verifier
    spawn_tool = _Subagents.spawn_for_units

    def hand_call_waits_for_the_ids(agent_id: str) -> bool:
        if agent_id == "candidate-verifier-1":
            assert picked.wait(5), "no verifier was started"
        return is_agent_id(agent_id)

    def verifier_waits_for_the_hand_call(
        self: _Subagents, role: Any, message: str, agent_id: str, check: Any
    ) -> Any:
        picked.set()
        assert refused.wait(5), "the hand call did not return"
        return start_verifier(self, role, message, agent_id, check)

    def hand_call_returns(self: _Subagents, *args: Any, **kwargs: Any) -> str:
        try:
            return spawn_tool(self, *args, **kwargs)
        finally:
            if kwargs.get("agent_id") == "candidate-verifier-1":
                refused.set()

    monkeypatch.setattr("muninn.flow.audit.is_agent_id", hand_call_waits_for_the_ids)
    monkeypatch.setattr(_Subagents, "start_verifier", verifier_waits_for_the_hand_call)
    monkeypatch.setattr(_Subagents, "spawn_for_units", hand_call_returns)
    scripted(env)
    both: Turn = lambda messages: calls(  # noqa: E731
        ("verify_candidates", {"prompt": f"{VERIFY}\nCheck the claim."}),
        spawn("NOTE", role="general", agent_id="candidate-verifier-1"),
    )

    run = start(env, *hunted(), both)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    replies = [reply.text for reply in tool_outputs(env.requests("main")[3].messages)[-2:]]
    [verified] = [reply for reply in replies if reply.startswith("verify_candidates:")]
    [hand] = [reply for reply in replies if not reply.startswith("verify_candidates:")]
    assert verified.splitlines()[0] == "verify_candidates: 3 verifiers ran: 3 applied"
    assert hand == (
        "error: no sub-agent started: agent_id candidate-verifier-1 is taken: muninn picked it "
        "for a sub-agent that one of its tools starts; each agent_id works once"
    )
    assert sorted(verifier_messages(env)) == sorted(FINGERPRINTS)
    assert sorted(
        sub.agent_id or ""
        for sub in env.store.list_subagents(run.id, "audit")
        if (sub.agent_id or "").startswith("candidate-verifier")
    ) == [f"candidate-verifier-{n}" for n in (1, 2, 3)]


def test_the_targets_and_their_material_come_from_one_read_of_the_ledger(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    scripted(env)
    changed = [False]
    original = audit_check._read_json

    def read_then_change(path: Path) -> object:
        read = original(path)
        if path.name == "coverage-ledger.json" and not changed[0]:
            changed[0] = True
            units = json.loads(path.read_text(encoding="utf-8"))
            units[0]["result_fingerprints"].append("src-late-one")
            path.write_text(json.dumps(units), encoding="utf-8")
        return read

    arm: Turn = lambda messages: calls(  # noqa: E731
        ("ledger_overview", {})
    )
    monkeypatch.setattr(audit_check, "_read_json", read_then_change)

    run = start(env, *hunted(), arm, verify())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert changed[0], "the ledger was never read"
    messages = verifier_messages(env)
    assert sorted(messages) == sorted(FINGERPRINTS)
    for message in messages.values():
        assert "Units of the coverage ledger that list it" in message


def test_a_cut_summary_leaves_out_the_lines_that_need_no_action_and_counts_them() -> None:
    replaced = {7, 150, 299}
    outcomes = [
        Outcome(
            f"src-finding-{number:04}",
            f"record-verifier-{number}",
            Kind.REPLACEMENT if number in replaced else Kind.VERIFIED,
            "replace" if number in replaced else "verified",
            "The title is wrong." if number in replaced else None,
            f"/replies/record-verifier-{number}.json",
        )
        for number in range(1, 301)
    ]

    shown = summary("verify_records", outcomes)

    assert len(shown) <= MAX_REPORTED_CHARACTERS
    lines = shown.splitlines()
    assert lines[0] == "verify_records: 300 verifiers ran: 297 verified, 3 replacement"
    kept = [line.split(" | ")[0] for line in lines if line.startswith("src-finding-")]
    assert [name for name in kept if name.endswith(("0007", "0150", "0299"))] == [
        "src-finding-0007",
        "src-finding-0150",
        "src-finding-0299",
    ]
    assert kept == sorted(kept)
    [marker] = [line for line in lines if "left out" in line]
    left = re.fullmatch(r"left out, no action needed: (\d+) verified", marker)
    assert left is not None, marker
    shown_verified = len(kept) - len(replaced)
    assert shown_verified + int(left.group(1)) == 297
    assert int(left.group(1)) > 0
    assert lines.index(marker) > max(lines.index(line) for line in lines if " | " in line)


def test_a_summary_that_fits_keeps_every_line_in_fingerprint_order() -> None:
    outcomes = [
        Outcome("src-a", "record-verifier-1", Kind.VERIFIED, "verified"),
        Outcome("src-b", "record-verifier-2", Kind.REPLACEMENT, "replace", "no"),
    ]

    shown = summary("verify_records", outcomes)

    assert [line.split(" | ")[0] for line in shown.splitlines()[1:3]] == ["src-a", "src-b"]
    assert "left out" not in shown


def test_a_record_verifier_whose_replies_all_hold_nan_is_unreadable_and_not_verified(
    env: Env,
) -> None:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        return text(f'{{"decision": "verified", "fingerprint": "{fingerprint}", "x": NaN}}')

    scripted(env, record_verifier=answer)

    run = start(env, *recorded(), verify_records(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = reply_to(env, 4)
    assert reply.splitlines()[0] == "verify_records: 1 verifier ran: 1 unreadable"
    assert "not applied, unreadable: the reply is not one JSON value" in reply
    assert "verified, nothing to change" not in reply


def test_an_empty_list_of_fingerprints_means_every_candidate_target(env: Env) -> None:
    scripted(env)

    run = start(
        env, *hunted(), put_records(needs_validation_record(SECOND)), verify(fingerprints=[])
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert list(summary_lines(reply_to(env, 4))) == [FIRST, THIRD]
    assert sorted(verifier_messages(env)) == [FIRST, THIRD]


def test_an_empty_list_of_fingerprints_means_every_record_target(env: Env) -> None:
    scripted(env)

    run = start(env, *recorded(), verify_records(fingerprints=[]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert list(summary_lines(reply_to(env, 4))) == [FIRST, SECOND]
    assert sorted(record_verifiers(env)) == [FIRST, SECOND]


def test_the_description_of_the_fingerprints_argument_says_an_empty_list_means_all(
    tmp_path: Path,
) -> None:
    tools = Verifiers(tmp_path, Replies(tmp_path), cast(Any, None), cast(Any, None), 1).tools()

    assert {tool.name for tool in tools} == {"verify_candidates", "verify_records"}
    for tool in tools:
        description = tool.args["fingerprints"]["description"]
        assert "empty list" in description, tool.name
        assert "every target" in description, tool.name
