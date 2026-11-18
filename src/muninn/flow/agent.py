import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from pydantic import BaseModel, ValidationError

from muninn.core.checks import Issue, SourceLines, check_result
from muninn.core.flow import AgentNode
from muninn.core.models import JsonObject
from muninn.core.results import NodeResult, ResultInParts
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
    if issubclass(task.schema, ResultInParts):
        return _answer_in_parts(task, task.schema, chat_model, transcript, structured_output)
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
    ask = _asker(chat_model, schema, structured_output)
    best: tuple[NodeResult, list[Issue]] | None = None
    mismatch = ""
    for round_number in range(MAX_REVIEW_ROUNDS + 1):
        answer = _invoke(ask, transcript)
        raw = answer["raw"]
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


def _answer_in_parts(
    task: AgentTask,
    schema: type[ResultInParts],
    chat_model: BaseChatModel,
    transcript: Transcript,
    structured_output: StructuredOutput,
) -> AgentAnswer:
    wanted = schema.wanted(task.earlier)
    if not wanted:
        return AgentAnswer(schema.empty().to_json(), [])
    answer_schema = schema.answer_schema()
    ask = _asker(chat_model, answer_schema, structured_output)
    rounds = -(-len(wanted) // schema.part_size) + MAX_REVIEW_ROUNDS + 1
    result = schema.empty()
    asked = wanted[: schema.part_size]
    transcript.add("muninn", HumanMessage(_first_part(len(wanted), asked)))
    parsed_once = False
    mismatch = ""
    for round_number in range(rounds):
        answer = _invoke(ask, transcript)
        raw = answer["raw"]
        parsed = answer.get("parsed")
        if isinstance(parsed, answer_schema):
            parsed_once = True
            read, unreadable = schema.read_answer(parsed)
            result = result.merged_with(read)
            left_out = result.left_out(wanted)
            open_issues = unreadable + [
                issue
                for issue in check_result(result, task.earlier, task.source_lines)
                if issue.where != schema.list_where
            ]
            if not left_out and not open_issues:
                break
            asked = left_out[: schema.part_size]
            feedback = _next_part(len(wanted), len(left_out), open_issues, asked)
        else:
            mismatch = f"result does not match {schema.schema_id()}: {answer.get('parsing_error')}"
            feedback = f"The {mismatch}\n{_again(asked)}"
        if round_number < rounds - 1:
            _send_back(transcript, raw, feedback)
    if not parsed_once:
        raise AgentError(mismatch)
    return AgentAnswer(result.to_json(), check_result(result, task.earlier, task.source_lines))


def _first_part(total: int, names: Sequence[str]) -> str:
    return (
        "You are done with tools. Give the result of this node as the structured answer, in parts. "
        f"The result has {total} entries. Start with these {len(names)}:\n{_listed(names)}"
    )


def _next_part(total: int, left_out: int, issues: Sequence[Issue], names: Sequence[str]) -> str:
    lines = [f"muninn kept {total - left_out} of {total} entries."]
    if issues:
        found = "\n".join(f"- {issue.message}" for issue in issues)
        lines.append(f"These entries have issues. Give them again, corrected:\n{found}")
    if names:
        lines.append(f"Next, give these {len(names)} entries:\n{_listed(names)}")
    lines.append("Give only these entries. muninn keeps every other entry as it is.")
    return "\n".join(lines)


def _again(names: Sequence[str]) -> str:
    if not names:
        return "Give the entries you were asked for again. muninn keeps every other entry as it is."
    return (
        f"Give these entries again:\n{_listed(names)}\n"
        "Give only these entries. muninn keeps every other entry as it is."
    )


def _listed(names: Sequence[str]) -> str:
    return "\n".join(f"- {name}" for name in names)


def _asker(
    chat_model: BaseChatModel, schema: type[BaseModel], structured_output: StructuredOutput
) -> Runnable[Any, Any]:
    return chat_model.with_structured_output(
        schema, include_raw=True, **STRUCTURED_OUTPUT[structured_output]
    )


def _invoke(ask: Runnable[Any, Any], transcript: Transcript) -> dict[str, Any]:
    answer = cast("dict[str, Any]", ask.invoke(transcript.messages))
    transcript.add("assistant", answer["raw"])
    return answer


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
