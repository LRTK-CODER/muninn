import base64
import itertools
import json
import threading
import urllib.parse
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx

TOKEN_PATH = "/oauth/token"
REVOKED_PATH = "/oauth/revoked"
CHATGPT_CLAIMS = "https://api.openai.com/auth"

USAGE = {
    "input_tokens": 10,
    "output_tokens": 5,
    "total_tokens": 15,
    "input_tokens_details": {"cached_tokens": 0},
    "output_tokens_details": {"reasoning_tokens": 0},
}


def fake_jwt(claims: dict[str, Any]) -> str:
    def part(data: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'none'})}.{part(claims)}.sig"


def id_token() -> str:
    return fake_jwt(
        {
            "email": "dev@example.test",
            CHATGPT_CLAIMS: {"chatgpt_account_id": "acct-fake", "chatgpt_plan_type": "plus"},
        }
    )


@dataclass(frozen=True, slots=True)
class Reply:
    status: int
    body: bytes
    content_type: str
    headers: dict[str, str] = field(default_factory=dict)


def with_headers(reply: Reply, headers: dict[str, str]) -> Reply:
    return replace(reply, headers={**reply.headers, **headers})


def usage_headers(
    primary: tuple[int, int, int] = (300, 63, 1_900_000_000),
    secondary: tuple[int, int, int] = (10080, 20, 1_900_400_000),
) -> dict[str, str]:
    """Headers for (window minutes, used percent, reset epoch) of each slot."""
    return {
        f"x-codex-{slot}-{name}": str(value)
        for slot, window in (("primary", primary), ("secondary", secondary))
        for name, value in zip(("window-minutes", "used-percent", "reset-at"), window, strict=True)
    }


@dataclass(frozen=True, slots=True)
class Seen:
    path: str
    headers: dict[str, str]
    payload: dict[str, Any]


def _events(events: list[dict[str, Any]]) -> Reply:
    chunks = [
        f"event: {e['type']}\ndata: {json.dumps({**e, 'sequence_number': i})}\n\n"
        for i, e in enumerate(events)
    ]
    return Reply(200, "".join(chunks).encode(), "text/event-stream")


_response_numbers = itertools.count(1)


def _new_response_id() -> str:
    return f"resp_fake_{next(_response_numbers)}"


def _response(
    status: str, output: list[dict[str, Any]], *, usage: bool, response_id: str
) -> dict[str, Any]:
    return {
        "id": response_id,
        "object": "response",
        "created_at": 1,
        "status": status,
        "model": "gpt-fake",
        "output": output,
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "store": False,
        **({"usage": USAGE} if usage else {}),
    }


def text_reply(text: str) -> Reply:
    rid = _new_response_id()
    item = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }
    where = {"output_index": 0, "item_id": "msg_1", "content_index": 0}
    return _events(
        [
            {
                "type": "response.created",
                "response": _response("in_progress", [], usage=False, response_id=rid),
            },
            {
                "type": "response.output_item.added",
                "output_index": 0,
                "item": {**item, "status": "in_progress", "content": []},
            },
            {
                "type": "response.content_part.added",
                **where,
                "part": {"type": "output_text", "text": "", "annotations": []},
            },
            {"type": "response.output_text.delta", **where, "delta": text},
            {"type": "response.output_text.done", **where, "text": text},
            {"type": "response.content_part.done", **where, "part": item["content"][0]},
            {"type": "response.output_item.done", "output_index": 0, "item": item},
            {
                "type": "response.completed",
                "response": _response("completed", [item], usage=True, response_id=rid),
            },
        ]
    )


def call_reply(name: str, args: dict[str, Any]) -> Reply:
    rid = _new_response_id()
    arguments = json.dumps(args)
    item = {
        "id": f"fc_{rid}",
        "type": "function_call",
        "call_id": f"call_{rid}",
        "name": name,
        "arguments": arguments,
        "status": "completed",
    }
    where = {"output_index": 0, "item_id": item["id"]}
    return _events(
        [
            {
                "type": "response.created",
                "response": _response("in_progress", [], usage=False, response_id=rid),
            },
            {
                "type": "response.output_item.added",
                "output_index": 0,
                "item": {**item, "arguments": "", "status": "in_progress"},
            },
            {"type": "response.function_call_arguments.delta", **where, "delta": arguments},
            {
                "type": "response.function_call_arguments.done",
                **where,
                "arguments": arguments,
                "name": name,
            },
            {"type": "response.output_item.done", "output_index": 0, "item": item},
            {
                "type": "response.completed",
                "response": _response("completed", [item], usage=True, response_id=rid),
            },
        ]
    )


def batched_call_reply(calls: list[tuple[str, dict[str, Any]]]) -> Reply:
    """Several calls in one reply, as the Codex backend sends them: no argument deltas."""
    rid = _new_response_id()
    items = [
        {
            "id": f"fc_{rid}_{i}",
            "type": "function_call",
            "call_id": f"call_{rid}_{i}",
            "name": name,
            "arguments": json.dumps(args),
            "status": "completed",
        }
        for i, (name, args) in enumerate(calls)
    ]
    events: list[dict[str, Any]] = [
        {
            "type": "response.created",
            "response": _response("in_progress", [], usage=False, response_id=rid),
        }
    ]
    for i, item in enumerate(items):
        events += [
            {
                "type": "response.output_item.added",
                "output_index": i,
                "item": {**item, "arguments": "", "status": "in_progress"},
            },
            {
                "type": "response.function_call_arguments.done",
                "output_index": i,
                "item_id": item["id"],
                "arguments": item["arguments"],
                "name": item["name"],
            },
            {"type": "response.output_item.done", "output_index": i, "item": item},
        ]
    events.append(
        {
            "type": "response.completed",
            "response": _response("completed", items, usage=True, response_id=rid),
        }
    )
    return _events(events)


def error_reply(status: int, error: dict[str, Any]) -> Reply:
    return Reply(status, json.dumps({"error": error}).encode(), "application/json")


def usage_limit_reply(resets_at: int) -> Reply:
    return error_reply(
        429,
        {
            "type": "usage_limit_reached",
            "message": "limit",
            "plan_type": "plus",
            "resets_at": resets_at,
        },
    )


def failed_response_reply(code: str, message: str = "the response failed") -> Reply:
    rid = _new_response_id()
    failed = {
        **_response("failed", [], usage=False, response_id=rid),
        "error": {"code": code, "message": message},
    }
    return _events(
        [
            {
                "type": "response.created",
                "response": _response("in_progress", [], usage=False, response_id=rid),
            },
            {"type": "response.failed", "response": failed},
        ]
    )


def stream_error_reply(error: dict[str, Any]) -> Reply:
    return _events([{"type": "error", "error": error}])


def flat_stream_error_reply(code: str, message: str = "the stream failed") -> Reply:
    return _events([{"type": "error", "code": code, "message": message}])


@dataclass
class FakeCodex:
    """A local stand-in for the Codex endpoint and the OAuth token endpoint."""

    port: int = 0
    replies: list[Reply] = field(default_factory=list)
    script: Callable[[dict[str, Any]], Reply] | None = None
    requests: list[Seen] = field(default_factory=list)
    token_requests: list[dict[str, str]] = field(default_factory=list)

    @property
    def token_url(self) -> str:
        return f"http://127.0.0.1:{self.port}{TOKEN_PATH}"

    def client(self) -> httpx.Client:
        return httpx.Client(transport=_ToLocalhost(self.port))

    def payloads(self) -> list[dict[str, Any]]:
        return [seen.payload for seen in self.requests]


class _ToLocalhost(httpx.HTTPTransport):
    def __init__(self, port: int) -> None:
        super().__init__()
        self._port = port

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        request.url = request.url.copy_with(scheme="http", host="127.0.0.1", port=self._port)
        return super().handle_request(request)


def _handler(fake: FakeCodex) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers["content-length"]))
            if self.path == REVOKED_PATH:
                self._send(Reply(400, b'{"error": "invalid_grant"}', "application/json"))
                return
            if self.path == TOKEN_PATH:
                form = dict(urllib.parse.parse_qsl(raw.decode()))
                fake.token_requests.append(form)
                number = len(fake.token_requests)
                body = {
                    "access_token": f"FAKE-ACCESS-{number}",
                    "refresh_token": f"FAKE-REFRESH-{number}",
                    "id_token": id_token(),
                    "expires_in": 3600,
                }
                self._send(Reply(200, json.dumps(body).encode(), "application/json"))
                return
            headers = {key.lower(): value for key, value in self.headers.items()}
            fake.requests.append(Seen(self.path, headers, json.loads(raw)))
            reply = fake.script(json.loads(raw)) if fake.script else fake.replies.pop(0)
            self._send(reply)

        def _send(self, reply: Reply) -> None:
            self.send_response(reply.status)
            self.send_header("content-type", reply.content_type)
            for name, value in reply.headers.items():
                self.send_header(name, value)
            self.send_header("content-length", str(len(reply.body)))
            self.end_headers()
            self.wfile.write(reply.body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    return Handler


@contextmanager
def fake_codex() -> Iterator[FakeCodex]:
    fake = FakeCodex()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(fake))
    fake.port = server.server_port
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    try:
        yield fake
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
