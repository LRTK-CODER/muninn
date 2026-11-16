import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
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

SUBMIT_TOOL = "submit_result"
SUBMIT_INSTRUCTION = (
    f"When you have read what you need, call the {SUBMIT_TOOL} tool with the final result of "
    "this node. Do not write the result as text first. "
    "Call it alone, not together with other tools."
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
class Submission:
    """A call of the submit tool that ended the tool loop. `args` is None when unreadable."""

    reply: AIMessage
    args: dict[str, Any] | None
    error: str = ""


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
    transcript.add("muninn", HumanMessage(SUBMIT_INSTRUCTION))
    submission = _use_tools(
        chat_model, tools, _submit_tool(task.schema, structured_output), transcript
    )
    if submission is None:
        transcript.add("muninn", HumanMessage(FINAL_INSTRUCTION))
    return _answer(task, chat_model, transcript, structured_output, submission)


def _submit_tool(schema: type[NodeResult], structured_output: StructuredOutput) -> dict[str, Any]:
    strict = True if structured_output is StructuredOutput.STRICT_TOOL else None
    tool = convert_to_openai_tool(schema, strict=strict)
    function = tool["function"]
    description = f"Submit the final result of this node. {function.get('description', '')}"
    return {**tool, "function": {**function, "name": SUBMIT_TOOL, "description": description}}


def _use_tools(
    chat_model: BaseChatModel,
    tools: Sequence[BaseTool],
    submit_tool: dict[str, Any],
    transcript: Transcript,
) -> Submission | None:
    by_name = {tool.name: tool for tool in tools}
    caller = chat_model.bind_tools([*tools, submit_tool])
    for _ in range(MAX_MODEL_CALLS):
        reply = caller.invoke(transcript.messages)
        if not isinstance(reply, AIMessage):
            raise AgentError(f"model returned {type(reply).__name__}, expected an AI message")
        transcript.add("assistant", reply)
        calls = reply.tool_calls
        if not calls:
            for invalid in reply.invalid_tool_calls:
                if invalid["name"] == SUBMIT_TOOL:
                    return Submission(reply, None, invalid["error"] or "unreadable arguments")
            return None
        if len(calls) == 1 and calls[0]["name"] == SUBMIT_TOOL:
            return Submission(reply, calls[0]["args"])
        for call in calls:
            if call["name"] == SUBMIT_TOOL:
                transcript.add(
                    "muninn",
                    ToolMessage(
                        content=f"error: call {SUBMIT_TOOL} alone, after the other tools returned",
                        tool_call_id=call["id"],
                        name=call["name"],
                    ),
                )
                continue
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
    submission: Submission | None,
) -> AgentAnswer:
    schema = task.schema
    ask = chat_model.with_structured_output(
        schema, include_raw=True, **STRUCTURED_OUTPUT[structured_output]
    )
    best: tuple[NodeResult, list[Issue]] | None = None
    mismatch = ""
    for round_number in range(MAX_REVIEW_ROUNDS + 1):
        if submission is None:
            answer = cast("dict[str, Any]", ask.invoke(transcript.messages))
            raw = answer["raw"]
            transcript.add("assistant", raw)
        else:
            answer = _parse_submission(schema, submission)
            raw, submission = submission.reply, None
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


def _parse_submission(schema: type[NodeResult], submission: Submission) -> dict[str, Any]:
    if submission.args is None:
        return {"parsed": None, "parsing_error": submission.error}
    try:
        return {"parsed": schema.model_validate(submission.args), "parsing_error": None}
    except ValidationError as error:
        return {"parsed": None, "parsing_error": error}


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
