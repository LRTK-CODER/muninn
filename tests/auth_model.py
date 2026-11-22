import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from fakes import ScriptedChatModel, text, tool_call
from muninn.core.flow import BUNDLED_FLOWS, load_flow

CONTEXT_PREFIX = "Results of earlier nodes:\n"
ROUTE = re.compile(r"^(?P<file>[^:]+):(?P<line>\d+):\s*router\.(?P<method>\w+)\('(?P<path>[^']+)'")
MARKER = re.compile(r"^(?P<file>[^:]+):(?P<line>\d+):(?P<text>.*)$")


def node_by_prompt(flow_file: Path = BUNDLED_FLOWS / "auth" / "flow.yaml") -> dict[str, str]:
    return {node.prompt: node.id for node in load_flow(flow_file).agent_nodes}


def _outputs(messages: Sequence[BaseMessage]) -> list[str]:
    return [message.text for message in messages if isinstance(message, ToolMessage)]


def _earlier(messages: Sequence[BaseMessage]) -> dict[str, Any]:
    context = messages[1].text
    if not context.startswith(CONTEXT_PREFIX):
        return {}
    earlier: dict[str, Any] = json.loads(context.removeprefix(CONTEXT_PREFIX))
    return earlier


def _routes(grep_output: str) -> list[dict[str, Any]]:
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for line in grep_output.splitlines():
        match = ROUTE.match(line)
        if match:
            key = (match["method"].upper(), re.sub(r":(\w+)", r"{\1}", match["path"]))
            place = {"file": match["file"], "line": int(match["line"])}
            seen.setdefault(key, _listed(key[0], key[1], place))
    return list(seen.values())


def _listed(method: str, path: str, place: dict[str, Any]) -> dict[str, Any]:
    body = {"media_type": "application/json", "fields": []} if method == "POST" else None
    return {
        "method": method,
        "path": path,
        "summary": f"Serves {method} {path}.",
        "evidence": [place],
        "parameters": [
            {
                "name": name,
                "in": "path",
                "type": "string",
                "required": True,
                "description": f"The {name} in the path.",
                "evidence": [place],
            }
            for name in re.findall(r"\{(\w+)\}", path)
        ],
        "request_body": body,
    }


def _marker_at(grep_output: str, file: str, line: int) -> str:
    for row in grep_output.splitlines():
        match = MARKER.match(row)
        if match and (match["file"], int(match["line"])) == (file, line):
            return match["text"]
    return ""


class FakeshopAuditor:
    """Plays the three bundled prompts as a reader of the fakeshop tree would.

    It asks the tools questions and builds each answer from what the tools returned.
    """

    def __init__(self) -> None:
        self._nodes = node_by_prompt()

    def model(self) -> ScriptedChatModel:
        return ScriptedChatModel(respond=self.respond, answer=self.answer)

    def respond(self, messages: Sequence[BaseMessage]) -> AIMessage:
        node, outputs = self._nodes[messages[0].text], _outputs(messages)
        if node == "endpoints":
            if not outputs:
                return tool_call("list_files", {"path": "."})
            if len(outputs) == 1:
                return tool_call("grep", {"pattern": r"router\.\w+\("}, "c2")
            return text("Read every route declaration.")
        if node == "auth":
            if not outputs:
                return tool_call("grep", {"pattern": r"requireLogin,|gateway"})
            return text("Matched the routes against the checks.")
        return text("Summarizing.")

    def answer(self, messages: Sequence[BaseMessage]) -> dict[str, Any]:
        node, outputs = self._nodes[messages[0].text], _outputs(messages)
        earlier = _earlier(messages)
        if node == "endpoints":
            return {"endpoints": _routes(outputs[-1])}
        if node == "auth":
            listed = earlier["endpoints"]["endpoints"]
            return {"endpoints": [_judge(item, outputs[0]) for item in listed]}
        return {"text": _summary(earlier["auth"]["endpoints"])}


def _judge(item: dict[str, Any], marker_lines: str) -> dict[str, Any]:
    place = item["evidence"][0]
    marker = _marker_at(marker_lines, place["file"], place["line"])
    if "requireLogin" in marker:
        access, reason = "authenticated", "The route runs requireLogin before the handler."
    elif "gateway" in marker:
        access, reason = "unknown", "A comment says a gateway outside this source may guard it."
    else:
        access, reason = "public", "No check applies to the route."
    return {
        "method": item["method"],
        "path": item["path"],
        "access": access,
        "reason": reason,
        "found_by": "agent",
        "evidence": [place],
    }


def _summary(endpoints: list[dict[str, Any]]) -> str:
    public = sum(item["access"] == "public" for item in endpoints)
    return f"{len(endpoints)} endpoints, {public} public."
