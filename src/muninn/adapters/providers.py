from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from muninn.adapters.api import ApiProvider
from muninn.adapters.codex import CodexProvider
from muninn.core.errors import ModelUnavailableError
from muninn.core.flow import ModelSpec
from muninn.flow.ports import ChatModel, ModelProvider


@dataclass(frozen=True, slots=True)
class ProviderTable:
    """Hands each model to the adapter registered for its provider."""

    adapters: Mapping[str, ModelProvider]

    def chat_model(self, spec: ModelSpec) -> ChatModel:
        adapter = self.adapters.get(spec.provider)
        if adapter is None:
            raise ModelUnavailableError(
                f"{spec} is not available: no adapter for provider {spec.provider!r}"
            )
        return adapter.chat_model(spec)


def default_providers(home: Path, env_file: Path) -> ProviderTable:
    return ProviderTable(
        {
            "codex": CodexProvider(home),
            "anthropic": ApiProvider("anthropic", env_file=env_file),
            "openai": ApiProvider("openai", env_file=env_file),
        }
    )
