from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

from fakes import ScriptedChatModel
from muninn.adapters.api import ApiProvider
from muninn.adapters.codex import CodexProvider
from muninn.adapters.providers import ProviderTable, default_providers
from muninn.core.errors import ModelUnavailableError
from muninn.core.flow import PROVIDERS, ModelSpec
from muninn.core.models import Billing
from muninn.flow.ports import ChatModel


class Recording:
    def __init__(self, name: str) -> None:
        self.name = name
        self.specs: list[ModelSpec] = []

    def chat_model(self, spec: ModelSpec) -> ChatModel:
        self.specs.append(spec)
        return ChatModel(
            model=ScriptedChatModel(respond=lambda _: AIMessage(""), answer=lambda _: {}),
            billing=Billing.API,
        )


def test_a_model_goes_to_the_adapter_of_its_provider() -> None:
    codex, anthropic = Recording("codex"), Recording("anthropic")
    table = ProviderTable({"codex": codex, "anthropic": anthropic})

    table.chat_model(ModelSpec.parse("anthropic:claude-fake"))

    assert codex.specs == []
    assert anthropic.specs == [ModelSpec.parse("anthropic:claude-fake")]


def test_a_provider_without_an_adapter_is_unavailable() -> None:
    table = ProviderTable({"codex": Recording("codex")})

    with pytest.raises(ModelUnavailableError, match=r"openai:gpt-fake.*openai"):
        table.chat_model(ModelSpec.parse("openai:gpt-fake"))


def test_every_provider_a_flow_may_name_has_an_adapter(tmp_path: Path) -> None:
    table = default_providers(tmp_path / "home", tmp_path / ".env")

    assert set(table.adapters) == set(PROVIDERS)
    assert isinstance(table.adapters["codex"], CodexProvider)
    assert isinstance(table.adapters["anthropic"], ApiProvider)
    assert isinstance(table.adapters["openai"], ApiProvider)


def test_the_table_text_does_not_show_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-real-key")

    table = default_providers(tmp_path / "home", tmp_path / ".env")

    assert "not-a-real-key" not in repr(table)
