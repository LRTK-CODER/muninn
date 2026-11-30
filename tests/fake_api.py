import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from fake_codex import Reply, Seen

ANTHROPIC_PATH = "/v1/messages"
OPENAI_PATH = "/v1/responses"


def anthropic_reply(
    args: dict[str, Any],
    *,
    input_tokens: int = 10,
    cache_read: int = 90,
    output_tokens: int = 5,
    tool: str = "Answer",
    call_id: str = "toolu_1",
) -> Reply:
    body = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-fake",
        "content": [{"type": "tool_use", "id": call_id, "name": tool, "input": args}],
        "stop_reason": "tool_use",
        "stop_sequence": None,
        "usage": {
            "input_tokens": input_tokens,
            "cache_read_input_tokens": cache_read,
            "cache_creation_input_tokens": 0,
            "output_tokens": output_tokens,
        },
    }
    return Reply(200, json.dumps(body).encode(), "application/json")


def anthropic_text_reply(text: str) -> Reply:
    body = {
        "id": "msg_2",
        "type": "message",
        "role": "assistant",
        "model": "claude-fake",
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {
            "input_tokens": 10,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
            "output_tokens": 5,
        },
    }
    return Reply(200, json.dumps(body).encode(), "application/json")


ABSENT: Any = object()


def anthropic_text_reply_with_usage(text: str, usage: Any) -> Reply:
    body = json.loads(anthropic_text_reply(text).body)
    if usage is ABSENT:
        del body["usage"]
    else:
        body["usage"] = usage
    return Reply(200, json.dumps(body).encode(), "application/json")


DECLINED_DETAILS = {
    "type": "refusal",
    "category": "cyber",
    "explanation": "The request was declined by a safety classifier.",
}


def anthropic_declined_reply(
    details: Any = DECLINED_DETAILS,
    *,
    content: list[dict[str, Any]] | None = None,
    usage: Any = None,
) -> Reply:
    """A reply the API declined: an HTTP 200 with `stop_reason: refusal`. `details` is the
    `stop_details` object, None for a null one, ABSENT for a reply that has no such key."""
    body = {
        "id": "msg_3",
        "type": "message",
        "role": "assistant",
        "model": "claude-fake",
        "content": content or [],
        "stop_reason": "refusal",
        "stop_sequence": None,
        "stop_details": details,
        "usage": {
            "input_tokens": 12,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
            "output_tokens": 3,
        }
        if usage is None
        else usage,
    }
    if details is ABSENT:
        del body["stop_details"]
    if usage is ABSENT:
        del body["usage"]
    return Reply(200, json.dumps(body).encode(), "application/json")


def openai_reply(
    args: dict[str, Any], *, prompt_tokens: int = 100, cached: int = 90, output_tokens: int = 5
) -> Reply:
    call = {
        "type": "function_call",
        "id": "fc_1",
        "call_id": "call_1",
        "name": "Answer",
        "arguments": json.dumps(args),
        "status": "completed",
    }
    body = {
        "id": "resp_1",
        "object": "response",
        "created_at": 1,
        "status": "completed",
        "model": "gpt-fake",
        "output": [call],
        "usage": {
            "input_tokens": prompt_tokens,
            "input_tokens_details": {"cached_tokens": cached},
            "output_tokens": output_tokens,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": prompt_tokens + output_tokens,
        },
    }
    return Reply(200, json.dumps(body).encode(), "application/json")


def openai_text_reply(text: str) -> Reply:
    message = {
        "type": "message",
        "id": "msg_1",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }
    body = {
        "id": "resp_2",
        "object": "response",
        "created_at": 1,
        "status": "completed",
        "model": "gpt-fake",
        "output": [message],
        "usage": {
            "input_tokens": 10,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 5,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 15,
        },
    }
    return Reply(200, json.dumps(body).encode(), "application/json")


def openai_refusal_reply(refusal: str) -> Reply:
    message = {
        "type": "message",
        "id": "msg_1",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "refusal", "refusal": refusal}],
    }
    body = {
        "id": "resp_4",
        "object": "response",
        "created_at": 1,
        "status": "completed",
        "model": "gpt-fake",
        "output": [message],
        "usage": {
            "input_tokens": 10,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 5,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 15,
        },
    }
    return Reply(200, json.dumps(body).encode(), "application/json")


def openai_failed_reply(code: str, message: str = "the response failed") -> Reply:
    body = {
        "id": "resp_3",
        "object": "response",
        "created_at": 1,
        "status": "failed",
        "model": "gpt-fake",
        "output": [],
        "error": {"code": code, "message": message},
    }
    return Reply(200, json.dumps(body).encode(), "application/json")


def failure_reply(
    status: int, message: str, headers: dict[str, str] | None = None, code: str | None = None
) -> Reply:
    body = {
        "type": "error",
        "error": {"type": "api_error", "message": message, "code": code, "param": None},
    }
    return Reply(status, json.dumps(body).encode(), "application/json", headers or {})


REQUEST_ID = "req_011CZfakefakefakefakefake"


def invalid_request_reply(
    message: str, status: int = 400, request_id: str | None = REQUEST_ID
) -> Reply:
    body: dict[str, Any] = {
        "type": "error",
        "error": {"type": "invalid_request_error", "message": message},
    }
    if request_id is not None:
        body["request_id"] = request_id
    return Reply(status, json.dumps(body).encode(), "application/json")


@dataclass
class FakeApi:
    """A local stand-in for the Anthropic and OpenAI chat endpoints."""

    port: int = 0
    replies: list[Reply] = field(default_factory=list)
    requests: list[Seen] = field(default_factory=list)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


def _handler(fake: FakeApi) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers["content-length"]))
            headers = {key.lower(): value for key, value in self.headers.items()}
            fake.requests.append(Seen(self.path, headers, json.loads(raw)))
            reply = fake.replies.pop(0)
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
def fake_api() -> Iterator[FakeApi]:
    fake = FakeApi()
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
