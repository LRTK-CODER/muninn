import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from pydantic import ValidationError

from muninn.core.checks import Issue, SourceLines, check_result
from muninn.core.flow import AgentNode
from muninn.core.models import JsonObject
from muninn.core.results import NodeResult
from muninn.flow.ports import StructuredOutput
from muninn.flow.transcript import Transcript

MAX_MODEL_CALLS = 40
MAX_REVIEW_ROUNDS = 2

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
    earlier_issues: Mapping[str, list[JsonObject]]
    source_lines: SourceLines


@dataclass(frozen=True, slots=True)
class AgentAnswer:
    result: JsonObject
    issues: list[Issue]


def run_agent(
    task: AgentTask,
    chat_model: BaseChatModel,
    tools: Sequence[BaseTool],
    transcript: Transcript,
    structured_output: StructuredOutput = StructuredOutput.STRICT_TOOL,
) -> AgentAnswer:
    transcript.add("system", SystemMessage(task.node.prompt))
    transcript.add("muninn", HumanMessage(_context(task.earlier)))
    if any(task.earlier_issues.values()):
        transcript.add("muninn", HumanMessage(_earlier_issues(task.earlier_issues)))
    _use_tools(chat_model, tools, transcript)
    transcript.add("muninn", HumanMessage(FINAL_INSTRUCTION))
    return _answer(task, chat_model, transcript, structured_output)


def _use_tools(
    chat_model: BaseChatModel, tools: Sequence[BaseTool], transcript: Transcript
) -> None:
    by_name = {tool.name: tool for tool in tools}
    caller = chat_model.bind_tools(list(tools)) if tools else chat_model
    for _ in range(MAX_MODEL_CALLS):
        reply = caller.invoke(transcript.messages)
        if not isinstance(reply, AIMessage):
            raise AgentError(f"model returned {type(reply).__name__}, expected an AI message")
        transcript.add("assistant", reply)
        if not reply.tool_calls:
            return
        for call in reply.tool_calls:
            transcript.add(
                "tool",
                ToolMessage(
                    content=_call_tool(by_name.get(call["name"]), call["args"]),
                    tool_call_id=call["id"],
                    name=call["name"],
                ),
            )
    raise AgentError(f"no final answer after {MAX_MODEL_CALLS} model calls")


def _answer(
    task: AgentTask,
    chat_model: BaseChatModel,
    transcript: Transcript,
    structured_output: StructuredOutput,
) -> AgentAnswer:
    schema = task.schema
    ask = chat_model.with_structured_output(
        schema, include_raw=True, **STRUCTURED_OUTPUT[structured_output]
    )
    best: tuple[NodeResult, list[Issue]] | None = None
    mismatch = ""
    for round_number in range(MAX_REVIEW_ROUNDS + 1):
        answer = cast("dict[str, Any]", ask.invoke(transcript.messages))
        raw = answer["raw"]
        transcript.add("assistant", raw)
        parsed = answer.get("parsed")
        if isinstance(parsed, schema):
            issues = check_result(parsed, task.earlier, task.source_lines)
            if best is None or len(issues) < len(best[1]):
                best = parsed, issues
            if not issues:
                break
            feedback = _review(issues)
        else:
            mismatch = f"result does not match {schema.schema_id()}: {answer.get('parsing_error')}"
            feedback = f"The {mismatch}\nGive the full corrected result."
        if round_number < MAX_REVIEW_ROUNDS:
            _send_back(transcript, raw, feedback)
    if best is None:
        raise AgentError(mismatch)
    return AgentAnswer(best[0].to_json(), best[1])


def _review(issues: Sequence[Issue]) -> str:
    listed = "\n".join(f"- {issue.where}: {issue.message}" for issue in issues)
    return (
        "muninn checked the result against the project source and found these issues:\n"
        f"{listed}\n"
        "Review each point against the source and give the full corrected result. "
        "Keep the entries that passed as they are."
    )


def _send_back(transcript: Transcript, raw: AIMessage, feedback: str) -> None:
    # Providers reject a conversation where a tool call has no tool result after it.
    call_ids = [call["id"] for call in (*raw.tool_calls, *raw.invalid_tool_calls) if call["id"]]
    if call_ids:
        for call_id in call_ids:
            transcript.add("muninn", ToolMessage(content=feedback, tool_call_id=call_id))
    else:
        transcript.add("muninn", HumanMessage(feedback))


def _context(earlier: Mapping[str, JsonObject]) -> str:
    if not earlier:
        return "No earlier node has produced a result."
    return "Results of earlier nodes:\n" + json.dumps(earlier, indent=2)


def _earlier_issues(issues: Mapping[str, list[JsonObject]]) -> str:
    left = {node_id: found for node_id, found in issues.items() if found}
    return (
        "muninn's checks still found these issues in earlier results after review. "
        "Treat the affected entries with care:\n" + json.dumps(left, indent=2)
    )


def _call_tool(tool: BaseTool | None, args: dict[str, Any]) -> str:
    if tool is None:
        return "error: no such tool"
    try:
        return str(tool.invoke(args))
    except ValidationError as error:
        return f"error: invalid arguments: {error}"
