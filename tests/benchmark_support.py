from collections.abc import Callable
from pathlib import Path
from typing import Any

from muninn.core.results import AuthenticatedEndpoint, EndpointAuth

BENCHMARK_DATA = Path(__file__).resolve().parent / "data" / "benchmark"
FAKESHOP_ANSWERS = BENCHMARK_DATA / "dev" / "answers" / "fakeshop.json"
FAKESHOP_SOURCE = BENCHMARK_DATA / "sources" / "fakeshop"
FAKESHOP_SNAPSHOT = (
    "content-sha256:0a509f08e6b0812a83b50a1c52bd8491d6de3892c0452520eb9ddbca4b352c8a"
)

type WriteAnswers = Callable[[dict[str, Any]], Path]


def claim(method: str, path: str, access: str) -> AuthenticatedEndpoint:
    return AuthenticatedEndpoint.model_validate(
        {
            "method": method,
            "path": path,
            "access": access,
            "reason": "test",
            "found_by": "agent",
            "evidence": [],
        }
    )


def result_of(*claims: AuthenticatedEndpoint) -> EndpointAuth:
    return EndpointAuth(endpoints=list(claims))
