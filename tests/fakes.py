import json
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from pydantic import BaseModel, Field, ValidationError

from muninn.core.errors import ModelUnavailableError, UsageLimitError
from muninn.core.flow import ModelSpec
from muninn.core.models import Billing
from muninn.core.usage import Usage
from muninn.flow.ports import ChatModel, StructuredOutput, not_measured

Respond = Callable[[Sequence[BaseMessage]], AIMessage]
Answer = Callable[[Sequence[BaseMessage]], dict[str, Any]]


def tool_call(name: str, args: dict[str, Any], call_id: str = "c1") -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"id": call_id, "name": name, "args": args}],
        usage_metadata={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
    )


def text(content: str) -> AIMessage:
    return AIMessage(
        content=content,
        usage_metadata={"input_tokens": 100, "output_tokens": 5, "total_tokens": 105},
    )


class ScriptedChatModel(BaseChatModel):
    """A chat model whose replies are computed from the conversation so far.

    Stock LangChain fake models lack bind_tools and with_structured_output.
    """

    respond: Respond
    answer: Answer
    calls: list[str] = Field(default_factory=list)
    structured_calls: list[str] = Field(default_factory=list)
    bound: list[list[str]] = Field(default_factory=list)
    failing: set[str] = Field(default_factory=set)
    limited: set[str] = Field(default_factory=set)
    structured_output: StructuredOutput = StructuredOutput.STRICT_TOOL

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        self._enter(messages)
        return ChatResult(generations=[ChatGeneration(message=self.respond(messages))])

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        *others, submit = tools
        assert isinstance(submit, dict)
        function = submit["function"]
        assert function["name"] == "submit_result"
        assert "properties" in function["parameters"]
        assert function.get("strict") is (
            True if self.structured_output is StructuredOutput.STRICT_TOOL else None
        )
        self.bound.append([tool.name for tool in others])
        return self

    def with_structured_output(self, schema: dict[str, Any] | type, **kwargs: Any) -> Any:
        assert kwargs["include_raw"] is True
        assert (
            kwargs["method"]
            == {
                StructuredOutput.STRICT_TOOL: "function_calling",
                StructuredOutput.JSON_SCHEMA: "json_schema",
            }[self.structured_output]
        )
        assert isinstance(schema, type)
        assert issubclass(schema, BaseModel)

        def structured(messages: Sequence[BaseMessage]) -> dict[str, Any]:
            self._enter(messages)
            self.structured_calls.append(messages[0].text)
            args = self.answer(messages)
            usage = {"input_tokens": 7, "output_tokens": 3, "total_tokens": 10}
            raw = (
                AIMessage(
                    content="",
                    tool_calls=[{"id": "final", "name": schema.__name__, "args": args}],
                    usage_metadata=usage,
                )
                if self.structured_output is StructuredOutput.STRICT_TOOL
                else AIMessage(content=json.dumps(args), usage_metadata=usage)
            )
            try:
                return {"raw": raw, "parsed": schema.model_validate(args), "parsing_error": None}
            except ValidationError as error:
                return {"raw": raw, "parsed": None, "parsing_error": error}

        return RunnableLambda(structured)

    def _enter(self, messages: Sequence[BaseMessage]) -> None:
        prompt = messages[0].text
        self.calls.append(prompt)
        if prompt in self.limited:
            raise UsageLimitError(f"usage limit reached for {prompt}")
        if prompt in self.failing:
            raise RuntimeError(f"model unavailable for {prompt}")


class FakeProvider:
    def __init__(
        self,
        model: ChatModel | None = None,
        *,
        unavailable: str | None = None,
        providers: frozenset[str] = frozenset({"codex"}),
    ) -> None:
        self._model = model
        self._unavailable = unavailable
        self._providers = providers

    def chat_model(self, spec: ModelSpec) -> ChatModel:
        if self._model is None or spec.provider not in self._providers:
            raise ModelUnavailableError(self._unavailable or f"no provider for {spec}")
        return self._model


def provider_for(
    model: ScriptedChatModel,
    providers: frozenset[str] = frozenset({"codex"}),
    usage: Callable[[], Usage | None] = not_measured,
) -> FakeProvider:
    return FakeProvider(
        ChatModel(
            model=model,
            billing=Billing.SUBSCRIPTION,
            usage=usage,
            structured_output=model.structured_output,
        ),
        providers=providers,
    )
