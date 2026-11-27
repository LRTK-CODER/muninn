import json
import re
from dataclasses import dataclass

import pytest

from audit_fixtures import needs_node
from closing.closing_support import Pool, Ran, Started, auditor, said
from muninn.core.pricing import TokenUsage
from sample_prices import sample_price

pytestmark = needs_node

FIRST_REPLY_TOKENS = TokenUsage(input_tokens=1000, cached_input_tokens=0, output_tokens=50)
FIRST_REPLY = sample_price("gpt-6-luna").cost(FIRST_REPLY_TOKENS)
CAP = round(FIRST_REPLY * 1.04, 6)
CAP_REASON = re.compile(r"spending cap of \$0\.00013 for openai reached \(\$[\d.]+ spent\)")


@dataclass
class Capped:
    first: Started
    second: Started
    set_cap: Ran
    status: Ran


@pytest.fixture(scope="package")
def capped(pool: Pool) -> Capped:
    scratch = pool.new("spend-cap")
    set_cap = scratch.run("spend", "cap", "openai", str(CAP))
    first = scratch.start(script=auditor({"run_status": "complete"}), flow=pool.flows.agent)
    second = scratch.start(script=auditor({"run_status": "complete"}), flow=pool.flows.agent)
    status = scratch.run("spend", "status", "--json", "--run", first.id, "--run", second.id)
    return Capped(first, second, set_cap, status)


def test_22_the_cap_is_just_above_the_cost_of_the_first_reply_and_is_set_by_the_command(
    capped: Capped,
) -> None:
    assert capped.set_cap.code == 0, said("22 muninn spend cap exits 0", capped.set_cap.said)
    assert 0 < FIRST_REPLY < CAP < 2 * FIRST_REPLY, said(
        "22 the cap lies between the cost of one reply and the cost of two", (FIRST_REPLY, CAP)
    )


def test_23_a_run_past_the_cap_ends_as_stopped_with_the_cap_in_its_reason(capped: Capped) -> None:
    first = capped.first
    shown = first.scratch.run("run", "show", first.id)
    assert first.done.code == 130, said(
        "23 the run exits 130 and prints 'Run <ID>: stopped'",
        (first.done.code, first.done.first_line),
    )
    assert re.fullmatch(r"Run \S+: stopped", first.done.first_line), said(
        "23 the run exits 130 and prints 'Run <ID>: stopped'", first.done.first_line
    )
    assert CAP_REASON.search(shown.said), said(
        "23 run show gives the cap as the reason the run stopped", shown.said[-400:]
    )
    assert 1 <= first.done.calls <= 3, said(
        "23 the run made a few model calls before the cap held it", first.done.calls
    )


def test_24_a_second_run_in_another_process_is_refused_at_its_first_call_for_the_same_cap(
    capped: Capped,
) -> None:
    second = capped.second
    shown = second.scratch.run("run", "show", second.id)
    assert second.done.code == 130, said(
        "24 the second run exits 130 and prints 'Run <ID>: stopped'",
        (second.done.code, second.done.first_line),
    )
    assert second.done.calls == 0, said(
        "24 no model call of the second run reached the fake API", second.done.calls
    )
    assert CAP_REASON.search(shown.said), said(
        "24 run show gives the same cap as the reason", shown.said[-400:]
    )


def test_25_spend_status_json_shows_the_cap_and_the_spending_of_both_runs(capped: Capped) -> None:
    status = json.loads(capped.status.stdout)
    openai = status["providers"]["openai"]
    assert openai["cap_usd"] == CAP, said("25 the cap is the one that was set", openai)
    assert openai["spent_usd"] >= CAP, said("25 the spending reached the cap", openai)
    assert status["runs"][capped.first.id] > 0, said("25 the first run spent money", status["runs"])
    assert status["runs"][capped.second.id] == 0, said(
        "25 the second run spent nothing", status["runs"]
    )
