import socket
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel
from pydantic import SecretStr

from muninn.adapters.agent_engine import LangChainAgentEngine
from muninn.adapters.api import ApiChatAnthropic, ApiChatOpenAI
from muninn.core.errors import BudgetReachedError, ModelCallError
from muninn.core.models import Billing
from muninn.core.pricing import Price, Rates
from muninn.flow.allowance import Allowance
from muninn.flow.audit import MAIN, _Meter
from muninn.flow.ports import AgentSpec, ChatModel
from muninn.flow.transcript import Transcript


def closed_port() -> int:
    with closing(socket.socket()) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@contextmanager
def silent_server() -> Iterator[int]:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    accepted: list[socket.socket] = []

    def accept() -> None:
        try:
            while True:
                accepted.append(server.accept()[0])
        except OSError:
            return

    threading.Thread(target=accept, daemon=True).start()
    try:
        yield int(server.getsockname()[1])
    finally:
        server.close()
        for connection in accepted:
            connection.close()


def sdk_model(name: str, port: int) -> BaseChatModel:
    url = f"http://127.0.0.1:{port}"
    if name == "openai":
        return ApiChatOpenAI(
            model="m", api_key=SecretStr("k"), base_url=url, max_retries=0, timeout=0.3
        )
    return ApiChatAnthropic(
        model_name="m", stop=None, api_key=SecretStr("k"), base_url=url, max_retries=0, timeout=0.3
    )


def budgeted_conversation(
    name: str, port: int, sleeps: list[float]
) -> tuple[Transcript, Allowance, Any]:
    transcript = Transcript(
        SimpleNamespace(append_message=lambda *args: None),
        "run",
        "node",
        Price(Rates(1.0, 1.0, 1.0)),
    )
    allowance = Allowance(5.0)
    transcript.allowance = allowance
    spec = AgentSpec(MAIN, ChatModel(sdk_model(name, port), Billing.API), "System", [])
    conversation = LangChainAgentEngine(sleep=sleeps.append).open(spec, _Meter(transcript))
    return transcript, allowance, conversation


@pytest.mark.parametrize("name", ["anthropic", "openai"])
def test_a_connection_refused_through_the_real_sdk_is_tried_again_within_the_budget(
    name: str,
) -> None:
    sleeps: list[float] = []
    _, allowance, conversation = budgeted_conversation(name, closed_port(), sleeps)

    with pytest.raises(ModelCallError):
        conversation.send("Start.")

    assert len(sleeps) == 5
    assert allowance.cost_known


@pytest.mark.parametrize("name", ["anthropic", "openai"])
def test_a_read_timeout_through_the_real_sdk_stops_a_budgeted_conversation(name: str) -> None:
    sleeps: list[float] = []
    with silent_server() as port:
        _, allowance, conversation = budgeted_conversation(name, port, sleeps)

        with pytest.raises(BudgetReachedError, match="unknown"):
            conversation.send("Start.")

    assert len(sleeps) == 1
    assert not allowance.cost_known
