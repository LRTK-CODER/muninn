import json
import posixpath
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from pydantic import BaseModel, ValidationError

from muninn.core.checks import Issue, SourceLines, check_result
from muninn.core.flow import AgentNode
from muninn.core.models import JsonObject
from muninn.core.results import NodeResult, ResultInParts, parse_result
from muninn.flow.ports import StructuredOutput
from muninn.flow.transcript import Transcript

MAX_MODEL_CALLS = 40
MAX_REVIEW_ROUNDS = 2

FINAL_INSTRUCTION = (
    "You are done with tools. Give the final result of this node as the structured answer."
)
RESULT_AGAIN = (
    "Give the result of this node again as the structured answer. Take into account what the "
    "person told you. Give the full result, not only the entries that changed."
)
KEPT_EARLIER = "muninn kept this earlier result of yours, not your last answer:"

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
    parts = task.schema if issubclass(task.schema, ResultInParts) else None
    wanted = [] if parts is None else parts.wanted(task.earlier)
    if parts is not None and not wanted:
        return AgentAnswer(parts.empty().to_json(), [])
    transcript.add("system", SystemMessage(task.node.prompt))
    transcript.add("muninn", HumanMessage(_context(task.earlier)))
    if any(task.earlier_issues.values()):
        transcript.add("muninn", HumanMessage(_earlier_issues(task.earlier_issues)))
    read_files = _use_tools(chat_model, tools, transcript)
    if parts is not None:
        return _answer_in_parts(task, wanted, chat_model, transcript, structured_output)
    transcript.add("muninn", HumanMessage(FINAL_INSTRUCTION))
    said = said_before_the_answer(
        [
            ("assistant" if isinstance(m, AIMessage) else "muninn", m.text)
            for m in transcript.messages
        ]
    )
    return _answer(task, chat_model, transcript, structured_output, read_files, said=said)


def said_before_the_answer(turns: Sequence[tuple[str, str]]) -> str:
    """The last message with text that the node wrote before muninn asked for its structured answer.

    `turns` are the role and the text of each message of the conversation, as the run record
    stores them. Empty when the conversation holds no such request or no such message.
    """
    asked = next(
        (
            n
            for n, (role, said) in enumerate(turns)
            if role == "muninn" and said == FINAL_INSTRUCTION
        ),
        None,
    )
    if asked is None:
        return ""
    return next(
        (said for role, said in reversed(turns[:asked]) if role == "assistant" and said.strip()), ""
    )


def continue_conversation(
    chat_model: BaseChatModel, tools: Sequence[BaseTool], transcript: Transcript
) -> str:
    """Let the model answer the last message of the conversation, reading files as it likes, and
    return the text of its reply."""
    _use_tools(chat_model, tools, transcript)
    reply = transcript.messages[-1]
    if not reply.text.strip():
        raise AgentError(_no_answer(reply))
    return reply.text


def give_result_again(
    task: AgentTask,
    chat_model: BaseChatModel,
    transcript: Transcript,
    structured_output: StructuredOutput,
) -> AgentAnswer:
    """Ask a node for its result again after a person talked to it.

    The review starts from nothing: no earlier result is kept, so the entries the model dropped
    stay dropped, and the second look is not asked."""
    transcript.add("muninn", HumanMessage(RESULT_AGAIN))
    return _answer(task, chat_model, transcript, structured_output, set(), second_look=False)


def _no_answer(reply: BaseMessage) -> str:
    refusals = [
        str(block["refusal"])
        for block in reply.content
        if isinstance(block, dict) and block.get("type") == "refusal" and block.get("refusal")
    ]
    if refusals:
        return "the model refused to answer: " + " ".join(refusals)
    return "the model gave no answer text"


def _use_tools(
    chat_model: BaseChatModel, tools: Sequence[BaseTool], transcript: Transcript
) -> set[str]:
    read_files: set[str] = set()
    by_name = {tool.name: tool for tool in tools}
    caller = chat_model.bind_tools(list(tools)) if tools else chat_model
    for _ in range(MAX_MODEL_CALLS):
        transcript.allowance.check()
        reply = caller.invoke(transcript.messages)
        if not isinstance(reply, AIMessage):
            raise AgentError(f"model returned {type(reply).__name__}, expected an AI message")
        transcript.add("assistant", reply)
        if not reply.tool_calls:
            return read_files
        for call in reply.tool_calls:
            content = _call_tool(by_name.get(call["name"]), call["args"])
            path = call["args"].get("path")
            if call["name"] == "read_file" and isinstance(path, str) and not _failed(content):
                read_files.add(posixpath.normpath(path))
            transcript.add(
                "tool", ToolMessage(content=content, tool_call_id=call["id"], name=call["name"])
            )
    raise AgentError(f"no final answer after {MAX_MODEL_CALLS} model calls")


def _answer(  # noqa: PLR0913
    task: AgentTask,
    chat_model: BaseChatModel,
    transcript: Transcript,
    structured_output: StructuredOutput,
    read_files: Collection[str],
    *,
    second_look: bool = True,
    said: str | None = None,
) -> AgentAnswer:
    schema = task.schema
    ask = _asker(chat_model, schema, structured_output)
    best: tuple[NodeResult, list[Issue]] | None = None
    last: NodeResult | None = None
    mismatch = ""
    raw: AIMessage | None = None
    for round_number in range(MAX_REVIEW_ROUNDS + 1):
        answer = _invoke(ask, transcript)
        raw = answer["raw"]
        parsed = answer.get("parsed")
        if isinstance(parsed, schema):
            last = parsed
            candidate, note = _merged(parsed, best)
            issues = check_result(candidate, task.earlier, task.source_lines, said)
            if best is None or _better(candidate, issues, best):
                best = candidate, issues
            if not issues:
                break
            feedback = note + _review(issues)
        else:
            mismatch = f"result does not match {schema.schema_id()}: {answer.get('parsing_error')}"
            feedback = f"The {mismatch}\nGive the full corrected result."
        if round_number < MAX_REVIEW_ROUNDS:
            _send_back(transcript, raw, feedback)
    if best is None or raw is None:
        raise AgentError(mismatch)
    result, issues = best
    question = result.second_look_question(task.earlier, read_files) if second_look else None
    if question is not None:
        if result is not last:
            question = f"{KEPT_EARLIER}\n{json.dumps(result.to_json())}\n\n{question}"
        _send_back(transcript, raw, question)
        later = _invoke(ask, transcript).get("parsed")
        if isinstance(later, schema):
            result = result.with_second_look(later)
            issues = check_result(result, task.earlier, task.source_lines, said)
    return AgentAnswer(result.to_json(), issues)


def _answer_in_parts(
    task: AgentTask,
    wanted: Sequence[str],
    chat_model: BaseChatModel,
    transcript: Transcript,
    structured_output: StructuredOutput,
) -> AgentAnswer:
    schema = cast("type[ResultInParts]", task.schema)
    answer_schema = schema.answer_schema()
    ask = _asker(chat_model, answer_schema, structured_output)
    rounds = -(-len(wanted) // schema.part_size) + MAX_REVIEW_ROUNDS + 1
    result = schema.empty()
    request = _first_part(len(wanted), wanted[: schema.part_size])
    transcript.add("muninn", HumanMessage(request))
    reading: list[Issue] = []
    parsed_once = False
    mismatch = ""
    for round_number in range(rounds):
        answer = _invoke(ask, transcript)
        raw = answer["raw"]
        parsed = answer.get("parsed")
        if isinstance(parsed, answer_schema):
            parsed_once = True
            read, reading = schema.read_answer(parsed, wanted)
            result = result.merged_with(read)
            left_out = result.left_out(wanted)
            open_issues = reading + [
                issue
                for issue in check_result(result, task.earlier, task.source_lines)
                if issue.where != schema.list_where
            ]
            if not left_out and not open_issues:
                break
            shown = open_issues[: schema.part_size]
            names = left_out[: schema.part_size - len(shown)]
            request = feedback = _next_part(len(wanted), len(left_out), shown, names)
        else:
            mismatch = f"result does not match {schema.schema_id()}: {answer.get('parsing_error')}"
            feedback = f"The {mismatch}\n{request}"
        if round_number < rounds - 1:
            _send_back(transcript, raw, feedback)
    if not parsed_once:
        raise AgentError(mismatch)
    final = check_result(result, task.earlier, task.source_lines)
    return AgentAnswer(result.to_json(), list(dict.fromkeys([*reading, *final])))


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


def _listed(names: Sequence[str]) -> str:
    return "\n".join(f"- {name}" for name in names)


def _asker(
    chat_model: BaseChatModel, schema: type[BaseModel], structured_output: StructuredOutput
) -> Runnable[Any, Any]:
    return chat_model.with_structured_output(
        schema, include_raw=True, **STRUCTURED_OUTPUT[structured_output]
    )


def _invoke(ask: Runnable[Any, Any], transcript: Transcript) -> dict[str, Any]:
    transcript.allowance.check()
    answer = cast("dict[str, Any]", ask.invoke(transcript.messages))
    transcript.add("assistant", answer["raw"])
    return answer


def _better(
    candidate: NodeResult, issues: Sequence[Issue], kept: tuple[NodeResult, list[Issue]]
) -> bool:
    result, kept_issues = kept
    if len(issues) != len(kept_issues):
        return len(issues) < len(kept_issues)
    return candidate.is_fuller_than(result)


def _merged(
    answer: NodeResult, kept: tuple[NodeResult, list[Issue]] | None
) -> tuple[NodeResult, str]:
    """The answer with the passing entries of the kept result that it leaves out, and a note to the
    model about them that is empty when nothing was put back."""
    if kept is None:
        return answer, ""
    result, issues = kept
    flagged = {entry for issue in issues if (entry := issue.entry()) is not None}
    merged = answer.with_passing_entries_of(result, flagged)
    if merged is answer:
        return answer, ""
    count = merged.entry_count() - answer.entry_count()
    entries, them = ("entry", "it") if count == 1 else ("entries", "them")
    note = (
        f"Your last answer left out {count} {entries} of your earlier answer that had passed "
        f"muninn's checks. muninn put {them} back in the order of your earlier answer, and the "
        "positions below count in the merged result.\n"
    )
    return merged, note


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
    seen = {node_id: _seen_by_later_nodes(saved) for node_id, saved in earlier.items()}
    return "Results of earlier nodes:\n" + json.dumps(seen, indent=2)


def _seen_by_later_nodes(saved: JsonObject) -> JsonObject:
    result = parse_result(saved)
    return saved if result is None else result.for_later_nodes()


def _earlier_issues(issues: Mapping[str, list[JsonObject]]) -> str:
    left = {node_id: found for node_id, found in issues.items() if found}
    return (
        "muninn's checks still found these issues in earlier results after review. "
        "Treat the affected entries with care:\n" + json.dumps(left, indent=2)
    )


def _failed(content: str) -> bool:
    return content.startswith("error:")


def _call_tool(tool: BaseTool | None, args: dict[str, Any]) -> str:
    if tool is None:
        return "error: no such tool"
    try:
        return str(tool.invoke(args))
    except ValidationError as error:
        return f"error: invalid arguments: {error}"
