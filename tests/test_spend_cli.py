import json
import re
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from typer.testing import CliRunner, Result

from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import FakeProvider, ScriptedChatModel, chat_for
from muninn.adapters.run_store import LocalRunStore
from muninn.adapters.spend_book import LocalSpendBook
from muninn.cli.app import app
from muninn.core.models import Billing, RunStatus
from muninn.core.results import RESULT_SCHEMAS
from muninn.core.spend import Payer

runner = CliRunner()

RUN = "20261127-051219-0350"

# With the sample price of the scripted model the demo flow's replies cost: a tool call $0.00012,
# a text reply $0.00011 and a structured answer $0.000013.


@pytest.fixture(autouse=True)
def _demo_schemas(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, schema in SCHEMAS.items():
        monkeypatch.setitem(RESULT_SCHEMAS, name, schema)


@pytest.fixture
def book(muninn_home: Path) -> LocalSpendBook:
    return LocalSpendBook(muninn_home)


def spend(*args: str) -> Result:
    return runner.invoke(app, ["spend", *args])


def api_run(model: ScriptedChatModel, *args: str) -> Result:
    provider = FakeProvider(chat_for(model, Billing.API), providers=frozenset({"openai"}))
    return runner.invoke(app, ["run", *args], obj={"model_provider": provider})


def run_id_in(result: Result) -> str:
    match = re.search(r"Run (\d{8}-\d{6}-[0-9a-f]{4}):", result.output)
    assert match, result.output
    return match.group(1)


def test_status_json_has_the_form_devgates_reads(book: LocalSpendBook) -> None:
    book.set_cap("openai", 30.0)
    book.add_outside("openai", 16.13, "spent before the book existed")
    book.add(Payer("openai", Billing.API, RUN, "auth"), 0.19)

    result = spend("status", "--json", "--run", RUN)

    assert result.exit_code == 0, result.output
    assert result.stdout == (
        '{"providers": {"openai": {"cap_usd": 30.0, "spent_usd": 16.32, "unknown_replies": 0}}, '
        '"runs": {"20261127-051219-0350": 0.19}}\n'
    )


def test_status_json_with_no_cap_and_no_run_asked_for(book: LocalSpendBook) -> None:
    book.add(Payer("anthropic", Billing.API, RUN, "auth"), None)

    result = spend("status", "--json")

    assert result.stdout == (
        '{"providers": {"anthropic": {"cap_usd": null, "spent_usd": 0.0, "unknown_replies": 1}}, '
        '"runs": {}}\n'
    )


def test_status_of_an_empty_book(book: LocalSpendBook) -> None:
    assert spend("status", "--json").stdout == '{"providers": {}, "runs": {}}\n'
    plain = spend("status")
    assert plain.exit_code == 0
    assert plain.stdout == "No spending recorded and no cap set.\n"


def test_status_prints_the_cap_the_amount_spent_and_what_is_left(book: LocalSpendBook) -> None:
    book.set_cap("openai", 30.0)
    book.add(Payer("openai", Billing.API, RUN, "auth"), 16.32)
    book.add(Payer("anthropic", Billing.API, RUN, "report"), 1.5)

    result = spend("status", "--run", RUN)

    assert result.exit_code == 0, result.output
    assert result.stdout == (
        "anthropic: no cap, spent $1.50\n"
        "openai: cap $30.00, spent $16.32, left $13.68\n"
        "Run 20261127-051219-0350: $17.82\n"
    )


def test_status_names_the_replies_of_unknown_cost_when_there_are_some(
    book: LocalSpendBook,
) -> None:
    book.set_cap("openai", 1.0)
    book.add(Payer("openai", Billing.API, RUN, "auth"), 1.25)
    book.add(Payer("openai", Billing.API, RUN, "auth"), None)

    assert spend("status").stdout == (
        "openai: cap $1.00, spent $1.25, left $0.00, 1 reply of unknown cost\n"
    )


def test_cap_sets_and_replaces_a_cap_and_uncap_removes_it(book: LocalSpendBook) -> None:
    assert spend("cap", "openai", "30").exit_code == 0
    replaced = spend("cap", "openai", "12.5")

    assert replaced.exit_code == 0, replaced.output
    assert "openai: cap $12.50" in replaced.stdout
    assert book.cap("openai") == 12.5

    removed = spend("uncap", "openai")

    assert removed.exit_code == 0, removed.output
    assert book.cap("openai") is None
    assert spend("status", "--json").stdout == '{"providers": {}, "runs": {}}\n'


@pytest.mark.parametrize("command", [["cap", "mistral", "5"], ["uncap", "mistral"]])
def test_a_provider_muninn_does_not_know_is_refused(
    book: LocalSpendBook, command: list[str]
) -> None:
    result = spend(*command)

    assert result.exit_code == 1
    assert "unknown provider 'mistral'" in result.stderr
    assert "anthropic, openai" in result.stderr
    assert book.providers() == {}


def test_a_cap_on_codex_is_refused_because_codex_bills_a_subscription(
    book: LocalSpendBook,
) -> None:
    result = spend("cap", "codex", "5")

    assert result.exit_code == 1
    assert "subscription" in result.stderr
    assert "anthropic, openai" in result.stderr
    assert book.providers() == {}


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "abc"])
def test_a_cap_or_an_added_amount_that_is_not_above_zero_is_refused(
    book: LocalSpendBook, value: str
) -> None:
    capped = spend("cap", "openai", "--", value)
    added = spend("add", "openai", "--note", "outside", "--", value)

    assert capped.exit_code != 0
    assert added.exit_code != 0
    assert book.providers() == {}


def test_add_writes_a_line_for_money_spent_outside_the_book(book: LocalSpendBook) -> None:
    result = spend("add", "openai", "16.32", "--note", "OpenAI API spent on 2026-11-26 and 27")

    assert result.exit_code == 0, result.output
    assert book.spent("openai") == 16.32
    assert spend("status").stdout == "openai: no cap, spent $16.32\n"


@pytest.mark.parametrize("note", [None, "", "   "])
def test_add_needs_a_note(book: LocalSpendBook, note: str | None) -> None:
    result = spend("add", "openai", "1", *([] if note is None else ["--note", note]))

    assert result.exit_code != 0
    assert book.providers() == {}


def test_a_cap_just_above_the_first_reply_stops_the_run_and_resume_finishes_it_once_raised(
    muninn_home: Path, tmp_path: Path, book: LocalSpendBook
) -> None:
    create_project(LocalRunStore(muninn_home), tmp_path)
    flow = write_flow(tmp_path / "flow", "openai:scripted")
    model = demo_model()
    assert spend("cap", "openai", "0.00013").exit_code == 0

    started = api_run(model, "start", "demo", "--flow", str(flow))

    run_id = run_id_in(started)
    assert started.exit_code == 130, started.output
    assert (
        "Stopped because: spending cap of $0.00013 for openai reached ($0.00024 spent)"
        in started.output
    )
    assert f"Resume with: muninn run resume {run_id}" in started.output
    assert model.calls == ["LIST", "LIST"]
    assert LocalRunStore(muninn_home).get_run(run_id).status is RunStatus.STOPPED

    refused = api_run(model, "resume", run_id)

    assert refused.exit_code == 130, "the cap still holds for the resume"
    assert model.calls == ["LIST", "LIST"]

    assert spend("cap", "openai", "1").exit_code == 0
    resumed = api_run(model, "resume", run_id)

    assert resumed.exit_code == 0, resumed.output
    assert f"Run {run_id}: succeeded" in resumed.output


@pytest.fixture(params=["a folder", "a file that is not a database"])
def unreadable_book(muninn_home: Path, request: pytest.FixtureRequest) -> Path:
    muninn_home.mkdir(parents=True, exist_ok=True)
    path = muninn_home / "spend.db"
    if request.param == "a folder":
        path.mkdir()
    else:
        path.write_text("this is not a database")
    return path


def test_a_run_on_a_subscription_does_not_need_the_spending_book(
    muninn_home: Path, tmp_path: Path, unreadable_book: Path
) -> None:
    create_project(LocalRunStore(muninn_home), tmp_path)
    flow = write_flow(tmp_path / "flow", "codex:scripted")
    model = demo_model()
    provider = FakeProvider(chat_for(model, Billing.SUBSCRIPTION), providers=frozenset({"codex"}))

    result = runner.invoke(
        app,
        ["run", "start", "demo", "--flow", str(flow)],
        obj={"model_provider": provider},
    )

    assert result.exit_code == 0, result.output
    assert f"Run {run_id_in(result)}: succeeded" in result.output


def test_a_run_billed_to_an_api_fails_and_names_the_spending_book_it_cannot_read(
    muninn_home: Path, tmp_path: Path, unreadable_book: Path
) -> None:
    create_project(LocalRunStore(muninn_home), tmp_path)
    flow = write_flow(tmp_path / "flow", "openai:scripted")
    model = demo_model()

    result = api_run(model, "start", "demo", "--flow", str(flow))

    assert result.exit_code != 0
    assert str(unreadable_book) in result.output
    assert model.calls == [], "no model call is made without a book to charge it to"
    run = LocalRunStore(muninn_home).get_run(run_id_in(result))
    assert run.status is RunStatus.FAILED
    assert str(unreadable_book) in (run.stop_reason or "")


def test_status_counts_a_reply_of_unknown_cost_and_the_run_goes_on(
    muninn_home: Path, tmp_path: Path, book: LocalSpendBook
) -> None:
    create_project(LocalRunStore(muninn_home), tmp_path)
    flow = write_flow(tmp_path / "flow", "openai:scripted")
    model = demo_model()
    before = model.respond

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        reply = before(messages)
        return AIMessage(content=reply.content, tool_calls=reply.tool_calls)

    model.respond = respond
    book.set_cap("openai", 1.0)

    started = api_run(model, "start", "demo", "--flow", str(flow))

    assert started.exit_code == 0, started.output
    assert spend("status").stdout == (
        "openai: cap $1.00, spent $0.000039, left $0.999961, 6 replies of unknown cost\n"
    )


def test_cap_does_not_crash_when_another_command_removes_the_cap_first(
    book: LocalSpendBook, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_cap = LocalSpendBook.set_cap

    def set_then_removed_by_another_command(
        self: LocalSpendBook, provider: str, usd: float | None
    ) -> None:
        set_cap(self, provider, usd)
        if usd is not None:
            set_cap(self, provider, None)

    monkeypatch.setattr(LocalSpendBook, "set_cap", set_then_removed_by_another_command)

    result = spend("cap", "openai", "30")

    assert result.exit_code == 0, repr(result.exception)
    assert result.stdout.startswith("openai:")
    assert book.cap("openai") is None


def test_status_json_keeps_the_amounts_exact(book: LocalSpendBook) -> None:
    book.add(Payer("openai", Billing.API, RUN, "auth"), 0.0000004)

    result = spend("status", "--json", "--run", RUN)

    status = json.loads(result.stdout)
    assert status["providers"]["openai"]["spent_usd"] == 0.0000004
    assert status["runs"] == {RUN: 0.0000004}
    plain = spend("status", "--run", RUN).stdout
    assert plain == f"openai: no cap, spent $0.00\nRun {RUN}: $0.00\n", (
        "the plain output keeps its rounding"
    )


def test_status_reads_the_providers_and_the_runs_asked_for_in_one_read(
    book: LocalSpendBook, after_next_read: Callable[[Callable[[], None]], None]
) -> None:
    payer = Payer("openai", Billing.API, RUN, "auth")
    book.add(payer, 0.5)

    after_next_read(lambda: book.add(payer, 0.25))
    result = spend("status", "--json", "--run", RUN)

    status = json.loads(result.stdout)
    assert status["providers"]["openai"]["spent_usd"] == status["runs"][RUN] == 0.5
    assert book.run_spent(RUN) == 0.75, "the reply of the other command was written"
