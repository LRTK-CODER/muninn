import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from pydantic import ValidationError

from muninn.core.flow import AgentNode
from muninn.core.models import JsonObject
from muninn.core.results import NodeResult
from muninn.flow.ports import StructuredOutput
from muninn.flow.transcript import Transcript

MAX_MODEL_CALLS = 40

FINAL_INSTRUCTION = (
    "You are done with tools. Give the final result of this node as the structured answer."
)


STRUCTURED_OUTPUT: Mapping[StructuredOutput, dict[str, Any]] = {
    StructuredOutput.STRICT_TOOL: {"method": "function_calling", "strict": True},
    StructuredOutput.JSON_SCHEMA: {"method": "json_schema"},
}


class AgentError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class AgentTask:
    node: AgentNode
    schema: type[NodeResult]
    earlier: Mapping[str, JsonObject]


def run_agent(
    task: AgentTask,
    chat_model: BaseChatModel,
    tools: Sequence[BaseTool],
    transcript: Transcript,
    structured_output: StructuredOutput = StructuredOutput.STRICT_TOOL,
) -> JsonObject:
    schema = task.schema
    transcript.add("system", SystemMessage(task.node.prompt))
    transcript.add("muninn", HumanMessage(_context(task.earlier)))
    by_name = {tool.name: tool for tool in tools}
    caller = chat_model.bind_tools(list(tools)) if tools else chat_model

    for _ in range(MAX_MODEL_CALLS):
        reply = caller.invoke(transcript.messages)
        if not isinstance(reply, AIMessage):
            raise AgentError(f"model returned {type(reply).__name__}, expected an AI message")
        transcript.add("assistant", reply)
        if not reply.tool_calls:
            break
        for call in reply.tool_calls:
            transcript.add(
                "tool",
                ToolMessage(
                    content=_call_tool(by_name.get(call["name"]), call["args"]),
                    tool_call_id=call["id"],
                    name=call["name"],
                ),
            )
    else:
        raise AgentError(f"no final answer after {MAX_MODEL_CALLS} model calls")

    transcript.add("muninn", HumanMessage(FINAL_INSTRUCTION))
    answer = cast(
        "dict[str, Any]",
        chat_model.with_structured_output(
            schema, include_raw=True, **STRUCTURED_OUTPUT[structured_output]
        ).invoke(transcript.messages),
    )
    transcript.add("assistant", answer["raw"])
    parsed = answer.get("parsed")
    if not isinstance(parsed, schema):
        raise AgentError(
            f"result does not match {schema.schema_id()}: {answer.get('parsing_error')}"
        )
    return parsed.to_json()


def _context(earlier: Mapping[str, JsonObject]) -> str:
    if not earlier:
        return "No earlier node has produced a result."
    return "Results of earlier nodes:\n" + json.dumps(earlier, indent=2)


def _call_tool(tool: BaseTool | None, args: dict[str, Any]) -> str:
    if tool is None:
        return "error: no such tool"
    try:
        return str(tool.invoke(args))
    except ValidationError as error:
        return f"error: invalid arguments: {error}"
