from dataclasses import dataclass
from typing import Protocol

from langchain_core.language_models import BaseChatModel

from muninn.core.flow import ModelSpec
from muninn.core.models import Billing


@dataclass(frozen=True, slots=True)
class ChatModel:
    model: BaseChatModel
    billing: Billing


class ModelProvider(Protocol):
    def chat_model(self, spec: ModelSpec) -> ChatModel:
        """Return the chat model for spec, or raise ModelUnavailableError."""
        ...
