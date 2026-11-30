import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field, ValidationError

from muninn.core.errors import ModelUnavailableError, ToolUnavailableError, UsageLimitError
from muninn.core.flow import ModelSpec
from muninn.core.models import Billing
from muninn.core.tool_definition import ToolDefinition
from muninn.core.tool_execution import ToolExecution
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


@dataclass(frozen=True, slots=True)
class Request:
    """One call that reached the model: what it was sent, the tools bound to it, and its reply."""

    messages: list[BaseMessage]
    tools: tuple[str, ...] | None
    reply: AIMessage


class ScriptedChatModel(BaseChatModel):
    """A chat model whose replies are computed from the conversation so far.

    Stock LangChain fake models lack bind_tools and with_structured_output. Each reply is a copy, so
    a reply object reused by a script gets a fresh message id every time.
    """

    respond: Respond
    answer: Answer
    calls: list[str] = Field(default_factory=list)
    requests: list[Request] = Field(default_factory=list)
    failing: set[str] = Field(default_factory=set)
    limited: set[str] = Field(default_factory=set)
    resets_at: datetime | None = None
    limit_note: str = ""
    structured_output: StructuredOutput = StructuredOutput.STRICT_TOOL

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        self._enter(messages)
        reply = self.respond(messages).model_copy()
        bound: Sequence[BaseTool] | None = kwargs.get("tools")
        names = None if bound is None else tuple(tool.name for tool in bound)
        self.requests.append(Request(list(messages), names, reply))
        return ChatResult(generations=[ChatGeneration(message=reply)])

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self.bind(tools=list(tools), **kwargs)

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
            raise UsageLimitError(
                f"usage limit reached for {prompt}{self.limit_note}", self.resets_at
            )
        if prompt in self.failing:
            raise RuntimeError(f"model unavailable for {prompt}")


class FakeProvider:
    def __init__(
        self,
        model: ChatModel | None = None,
        *,
        unavailable: str | None = None,
        providers: frozenset[str] = frozenset({"codex"}),
        named: Mapping[str, ChatModel] | None = None,
    ) -> None:
        self._model = model
        self._unavailable = unavailable
        self._providers = providers
        self._named = named or {}

    def chat_model(self, spec: ModelSpec) -> ChatModel:
        if self._model is None or spec.provider not in self._providers:
            raise ModelUnavailableError(self._unavailable or f"no provider for {spec}")
        return self._named.get(str(spec), self._model)


def chat_for(
    model: ScriptedChatModel,
    billing: Billing = Billing.SUBSCRIPTION,
    usage: Callable[[], Usage | None] = not_measured,
) -> ChatModel:
    return ChatModel(
        model=model, billing=billing, usage=usage, structured_output=model.structured_output
    )


def provider_for(
    model: ScriptedChatModel,
    providers: frozenset[str] = frozenset({"codex"}),
    usage: Callable[[], Usage | None] = not_measured,
    named: Mapping[str, ChatModel] | None = None,
) -> FakeProvider:
    return FakeProvider(chat_for(model, usage=usage), providers=providers, named=named)


@dataclass(frozen=True, slots=True)
class ToolRun:
    tool: str
    source: Path
    run_id: str
    node_id: str


class FakeToolRunner:
    """A tool runner that starts no container. It prints `stdout` and exits with `exit_code`."""

    def __init__(
        self,
        stdout: str = '{"endpoints": []}',
        *,
        exit_code: int | None = 0,
        stderr: str = "",
        problem: str | None = None,
        unavailable: str | None = None,
    ) -> None:
        self.stdout = stdout
        self.exit_code = exit_code
        self.stderr = stderr
        self.problem = problem
        self.unavailable = unavailable
        self.prepared: list[str] = []
        self.runs: list[ToolRun] = []

    def prepare(self, tool: ToolDefinition) -> None:
        if self.unavailable is not None:
            raise ToolUnavailableError(self.unavailable)
        self.prepared.append(tool.name)

    def run(self, tool: ToolDefinition, source: Path, run_id: str, node_id: str) -> ToolExecution:
        self.runs.append(ToolRun(tool.name, source, run_id, node_id))
        return ToolExecution(
            argv=["docker", "run", tool.image],
            image=tool.image,
            image_id=f"sha256:{'b' * 64}",
            exit_code=self.exit_code,
            seconds=0.5,
            stdout=self.stdout,
            stderr=self.stderr,
            problem=self.problem,
        )
