import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import openai
import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from typer.testing import CliRunner

from demo import SCHEMAS, create_project, demo_model, write_flow
from fake_api import (
    ABSENT,
    REQUEST_ID,
    anthropic_text_reply,
    anthropic_text_reply_with_usage,
    fake_api,
    invalid_request_reply,
)
from fake_codex import Reply
from fakes import FakeProvider, ScriptedChatModel, chat_for
from muninn.adapters.api import ApiProvider
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.providers import ProviderTable
from muninn.adapters.run_store import LocalRunStore
from muninn.adapters.spend_book import LocalSpendBook
from muninn.cli.app import app
from muninn.core.errors import ModelCallError
from muninn.core.flow import ModelSpec, load_flow
from muninn.core.models import Billing, Run, RunStatus
from muninn.core.pricing import Price, Rates
from muninn.core.results import RESULT_SCHEMAS
from muninn.flow.runner import Engine

runner = CliRunner()

PRICES = {"scripted": Price(Rates(input=0.001, cached_input=0.001, output=0.002))}
TOOL_CALLS = "the call that uses tools"
STRUCTURED_ANSWER = "the call that asks for the structured answer"


class ProviderRejectedError(Exception):
    status_code = 400


def on_the_wire(transport_error: httpx2.TransportError) -> ModelCallError:
    sdk_error = openai.APIConnectionError(request=httpx2.Request("POST", "http://api.test/v1"))
    sdk_error.__cause__ = transport_error
    error = ModelCallError(f"API call failed: {sdk_error}")
    error.__cause__ = sdk_error
    return error


def refused_by_provider() -> ModelCallError:
    error = ModelCallError("the API returned status 400: bad request")
    error.__cause__ = ProviderRejectedError("bad request")
    return error


def read_timeout() -> ModelCallError:
    return on_the_wire(httpx2.ReadTimeout("read timed out"))


def connect_error() -> ModelCallError:
    return on_the_wire(httpx2.ConnectError("connection refused"))


def proxy_refused() -> ModelCallError:
    return on_the_wire(httpx2.ProxyError("the proxy refused the tunnel"))


def address_without_scheme() -> ModelCallError:
    return on_the_wire(httpx2.UnsupportedProtocol("the request URL has no http:// or https://"))


def reply_that_cannot_be_read_by_openai() -> Exception:
    cut_off = Reply(200, b'{"id": "resp_1", "object": "response", "outp', "application/json")
    return error_of_the_adapter("openai", cut_off, "{url}/v1")


def reply_that_cannot_be_read_by_anthropic() -> Exception:
    return error_of_the_adapter("anthropic", Reply(200, b"{}", "application/json"), "{url}")


def error_of_the_adapter(provider: str, reply: Reply, base_url: str) -> Exception:
    variable = f"{provider.upper()}_API_KEY"
    with fake_api() as server:
        server.replies.append(reply)
        api = ApiProvider(
            provider,
            home=Path("unused-home"),
            environ={variable: "not-a-real-key"},
            base_url=base_url.format(url=server.url),
        )
        model = api.chat_model(ModelSpec.parse(f"{provider}:model-fake")).model
        try:
            model.invoke([HumanMessage("hi")])
        except Exception as error:  # noqa: BLE001
            return error
    pytest.fail("the call did not fail")


def fail_node(model: ScriptedChatModel, prompt: str, site: str, error: Exception) -> None:
    before_respond, before_answer = model.respond, model.answer

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        if site == TOOL_CALLS and messages[0].text == prompt:
            raise error
        return before_respond(messages)

    def answer(messages: Sequence[BaseMessage]) -> dict[str, Any]:
        if site == STRUCTURED_ANSWER and messages[0].text == prompt:
            raise error
        return before_answer(messages)

    model.respond = respond
    model.answer = answer


def lines(home: Path) -> list[tuple[str, str, float | None]]:
    path = home / "spend.db"
    if not path.exists():
        return []
    with closing(sqlite3.connect(path)) as conn:
        rows = conn.execute("SELECT run_id, node_id, usd FROM spend ORDER BY rowid").fetchall()
    return [(run_id, node_id, usd) for run_id, node_id, usd in rows]


class Env:
    def __init__(
        self, home: Path, tmp_path: Path, saver: BaseCheckpointSaver[Any], model: ScriptedChatModel
    ) -> None:
        self.home = home
        self.store = LocalRunStore(home)
        self.project = create_project(self.store, tmp_path)
        self.flow_dir = tmp_path / "flow"
        write_flow(self.flow_dir, "openai:scripted")
        self.saver = saver
        self.model = model

    def start(self, billing: Billing = Billing.API) -> Run:
        provider = FakeProvider(chat_for(self.model, billing), providers=frozenset({"openai"}))
        engine = Engine(
            self.store,
            provider,
            self.saver,
            SCHEMAS,
            prices=PRICES,
            spend_book=LocalSpendBook(self.home),
        )
        return engine.start(self.project, load_flow(self.flow_dir / "flow.yaml", SCHEMAS))


@pytest.fixture(autouse=True)
def _demo_schemas(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, schema in SCHEMAS.items():
        monkeypatch.setitem(RESULT_SCHEMAS, name, schema)


@pytest.fixture
def env(muninn_home: Path, tmp_path: Path) -> Iterator[Env]:
    LocalRunStore(muninn_home)
    with open_checkpointer(muninn_home) as saver:
        yield Env(muninn_home, tmp_path, saver, demo_model())


def status() -> str:
    result = runner.invoke(app, ["spend", "status"])
    assert result.exit_code == 0, result.output
    return result.stdout


@pytest.mark.parametrize("site", [TOOL_CALLS, STRUCTURED_ANSWER])
def test_a_read_timeout_of_a_call_billed_to_an_api_leaves_a_line_of_unknown_cost(
    env: Env, site: str
) -> None:
    fail_node(env.model, "LIST", site, read_timeout())

    run = env.start()

    assert run.status is RunStatus.FAILED
    unknown = [line for line in lines(env.home) if line[2] is None]
    assert unknown == [(run.id, "list", None)], f"one line with no amount for {site}"
    assert "1 reply of unknown cost" in status()


@pytest.mark.parametrize("site", [TOOL_CALLS, STRUCTURED_ANSWER])
@pytest.mark.parametrize(
    "unreadable",
    [reply_that_cannot_be_read_by_openai, reply_that_cannot_be_read_by_anthropic],
    ids=["openai", "anthropic"],
)
def test_a_200_reply_that_cannot_be_read_leaves_a_line_of_unknown_cost(
    env: Env, site: str, unreadable: Any
) -> None:
    fail_node(env.model, "LIST", site, unreadable())

    run = env.start()

    assert run.status is RunStatus.FAILED
    unknown = [line for line in lines(env.home) if line[2] is None]
    assert unknown == [(run.id, "list", None)], f"one line with no amount for {site}"
    assert "1 reply of unknown cost" in status()


@pytest.mark.parametrize("site", [TOOL_CALLS, STRUCTURED_ANSWER])
@pytest.mark.parametrize(
    "failure",
    [refused_by_provider, connect_error, proxy_refused, address_without_scheme],
    ids=["400", "connect", "proxy", "no scheme"],
)
def test_a_failure_the_provider_reported_or_before_the_request_was_sent_leaves_no_line(
    env: Env, site: str, failure: Any
) -> None:
    fail_node(env.model, "LIST", site, failure())

    run = env.start()

    assert run.status is RunStatus.FAILED
    assert [line for line in lines(env.home) if line[2] is None] == []
    assert "unknown cost" not in status()


@pytest.mark.parametrize("site", [TOOL_CALLS, STRUCTURED_ANSWER])
def test_a_failed_call_of_a_model_billed_to_a_subscription_leaves_no_line(
    env: Env, site: str
) -> None:
    fail_node(env.model, "LIST", site, read_timeout())

    run = env.start(Billing.SUBSCRIPTION)

    assert run.status is RunStatus.FAILED
    assert lines(env.home) == []


def test_a_read_timeout_of_a_node_chat_leaves_a_line_of_unknown_cost(env: Env) -> None:
    started = env.start()
    assert started.status is RunStatus.SUCCEEDED
    known = lines(env.home)
    fail_node(env.model, "AUTH", TOOL_CALLS, read_timeout())
    provider = FakeProvider(chat_for(env.model, Billing.API), providers=frozenset({"openai"}))

    chat = runner.invoke(
        app,
        ["node", "chat", started.id, "auth", "--message", "Why is it guarded?"],
        obj={"model_provider": provider},
    )

    assert chat.exit_code == 1, chat.output
    [new_run] = [run for run in env.store.list_runs() if run.id != started.id]
    assert lines(env.home)[len(known) :] == [(new_run.id, "auth", None)]
    assert "1 reply of unknown cost" in status()


def write_flow_of_the_first_node(directory: Path, model: str) -> Path:
    path = write_flow(directory, model)
    whole = path.read_text(encoding="utf-8")
    path.write_text(whole[: whole.index("  - id: auth")], encoding="utf-8")
    return path


@pytest.mark.parametrize("usage", [ABSENT, None, {}], ids=["no usage key", "null", "empty"])
def test_an_anthropic_reply_that_gives_no_token_counts_leaves_a_line_of_unknown_cost(
    muninn_home: Path, tmp_path: Path, usage: Any
) -> None:
    store = LocalRunStore(muninn_home)
    project = create_project(store, tmp_path)
    flow = write_flow_of_the_first_node(tmp_path / "flow", "anthropic:model-fake")
    with fake_api() as server, open_checkpointer(muninn_home) as saver:
        server.replies.append(anthropic_text_reply_with_usage("hi", usage))
        server.replies.append(anthropic_text_reply('{"files": ["README.md"]}'))
        api = ApiProvider(
            "anthropic",
            home=muninn_home,
            environ={"ANTHROPIC_API_KEY": "not-a-real-key"},
            base_url=server.url,
        )
        engine = Engine(
            store,
            ProviderTable({"anthropic": api}),
            saver,
            SCHEMAS,
            prices={"model-fake": Price(Rates(input=0.001, cached_input=0.001, output=0.002))},
            spend_book=LocalSpendBook(muninn_home),
        )

        run = engine.start(project, load_flow(flow, SCHEMAS))

        asked = len(server.requests)
    amounts = [amount for _, _, amount in lines(muninn_home)]
    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert asked == 2, "the reply with no token counts and the structured answer"
    assert amounts[0] is None, "the reply with no token counts has a line with no amount"
    assert amounts[1:] == [pytest.approx(10 * 0.001 + 5 * 0.002)], "the next reply has its amount"
    assert "1 reply of unknown cost" in status()


ACCOUNT_LIMIT = (
    "You have reached your specified API usage limits. "
    "You will regain access on 2026-12-01 at 00:00 UTC."
)


def run_that_meets_the_usage_limit_of_an_anthropic_account(
    muninn_home: Path, tmp_path: Path, reply: Reply
) -> tuple[Run, int]:
    store = LocalRunStore(muninn_home)
    project = create_project(store, tmp_path)
    flow = write_flow_of_the_first_node(tmp_path / "flow", "anthropic:model-fake")
    with fake_api() as server, open_checkpointer(muninn_home) as saver:
        server.replies.append(reply)
        api = ApiProvider(
            "anthropic",
            home=muninn_home,
            environ={"ANTHROPIC_API_KEY": "not-a-real-key"},
            base_url=server.url,
        )
        engine = Engine(
            store,
            ProviderTable({"anthropic": api}),
            saver,
            SCHEMAS,
            prices={"model-fake": Price(Rates(input=0.001, cached_input=0.001, output=0.002))},
            spend_book=LocalSpendBook(muninn_home),
        )

        run = engine.start(project, load_flow(flow, SCHEMAS))

        return run, len(server.requests)


def test_a_run_that_meets_the_usage_limit_of_an_anthropic_account_stops_with_the_time(
    muninn_home: Path, tmp_path: Path
) -> None:
    run, asked = run_that_meets_the_usage_limit_of_an_anthropic_account(
        muninn_home, tmp_path, invalid_request_reply(ACCOUNT_LIMIT)
    )

    resets_at = datetime(2026, 12, 1, tzinfo=UTC).astimezone()
    assert run.status is RunStatus.STOPPED, run.stop_reason
    assert run.stop_reason is not None
    assert "usage limit" in run.stop_reason
    assert f"{resets_at:%Y-%m-%d %H:%M %Z}" in run.stop_reason
    assert asked == 1
    assert [line for line in lines(muninn_home) if line[2] is None] == []


def test_a_run_that_meets_the_usage_limit_of_an_anthropic_account_stops_with_the_request_id(
    muninn_home: Path, tmp_path: Path
) -> None:
    run, _ = run_that_meets_the_usage_limit_of_an_anthropic_account(
        muninn_home, tmp_path, invalid_request_reply(ACCOUNT_LIMIT)
    )

    assert run.status is RunStatus.STOPPED, run.stop_reason
    assert run.stop_reason is not None
    assert REQUEST_ID in run.stop_reason
