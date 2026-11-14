import shutil
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from benchmarks.scoring.answers import AnswerFile, Case
from muninn.adapters.run_store import LocalRunStore
from muninn.core.models import Billing, NodeRun, NodeStatus, Project, Run, RunStatus
from muninn.core.results import AuthenticatedEndpoint, EndpointAuth

BENCHMARK_DATA = Path(__file__).resolve().parent / "data" / "benchmark"
FAKESHOP_ANSWERS = BENCHMARK_DATA / "dev" / "answers" / "fakeshop.json"
FAKESHOP_SOURCE = BENCHMARK_DATA / "sources" / "fakeshop"
PINNED_HASH = "0a509f08e6b0812a83b50a1c52bd8491d6de3892c0452520eb9ddbca4b352c8a"
FAKESHOP_SNAPSHOT = f"content-sha256:{PINNED_HASH}"
GIT = shutil.which("git") or "git"
T0 = datetime(2026, 11, 14, 15, 30, 0, tzinfo=UTC)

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


PERFECT = (
    claim("GET", "/health", "public"),
    claim("GET", "/products", "public"),
    claim("GET", "/products/:productId", "public"),
    claim("POST", "/products", "authenticated"),
    claim("DELETE", "/products/:productId", "authenticated"),
    claim("GET", "/admin/stats", "unknown"),
)

ONE_OF_THREE_PUBLIC = (
    claim("GET", "/health", "public"),
    claim("GET", "/products", "authenticated"),
    claim("GET", "/products/:productId", "authenticated"),
    claim("POST", "/products", "authenticated"),
    claim("DELETE", "/products/:productId", "authenticated"),
    claim("GET", "/admin/stats", "unknown"),
)


def record_run(
    store: LocalRunStore,
    *,
    run_id: str,
    claims: tuple[AuthenticatedEndpoint, ...] = PERFECT,
    project: str = "fakeshop",
    minute: int = 0,
    status: RunStatus = RunStatus.SUCCEEDED,
    source_snapshot: str = FAKESHOP_SNAPSHOT,
    human_message: bool = False,
    note: str | None = None,
    with_result: bool = True,
    cost: float | None = 0.25,
) -> str:
    started = T0 + timedelta(minutes=minute)
    if all(existing.name != project for existing in store.list_projects()):
        store.add_project(
            Project(name=project, source="/src", source_snapshot=source_snapshot, created_at=T0)
        )
    store.save_run(
        Run(
            id=run_id,
            project=project,
            flow_name="simple",
            flow_sha256="f" * 64,
            source_snapshot=source_snapshot,
            status=status,
            started_at=started,
            ended_at=started + timedelta(seconds=90),
            note=note,
        )
    )
    for position, node_id in enumerate(("list", "auth", "report")):
        store.save_node_run(
            NodeRun(
                run_id=run_id,
                node_id=node_id,
                position=position,
                kind="agent",
                status=NodeStatus.SUCCEEDED,
                input_tokens=1000,
                output_tokens=100,
                billing=Billing.SUBSCRIPTION,
                cost_usd=cost,
            )
        )
        store.append_message(run_id, node_id, {"role": "muninn", "content": "context"})
        store.append_message(run_id, node_id, {"role": "assistant", "content": "done"})
    if with_result:
        store.write_node_result(run_id, "auth", result_of(*claims).to_json())
    if human_message:
        store.append_message(run_id, "list", {"role": "user", "content": "try the admin routes"})
    return run_id


def git(directory: Path, *arguments: str) -> str:
    done = subprocess.run(  # noqa: S603
        [
            GIT,
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *arguments,
        ],
        cwd=directory,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def make_repository(root: Path, subdirectory: str) -> tuple[Path, str]:
    repository = root / "origin"
    repository.mkdir()
    git(repository, "init", "--quiet", "--initial-branch", "trunk")
    shutil.copytree(FAKESHOP_SOURCE, repository / subdirectory, symlinks=True, dirs_exist_ok=True)
    return repository, commit_all(repository)


def commit_all(repository: Path) -> str:
    git(repository, "add", "--all")
    git(repository, "commit", "--quiet", "--message", "fixture")
    return git(repository, "rev-parse", "HEAD")


def case_for(
    fakeshop_raw: dict[str, Any],
    repository: Path,
    commit: str,
    *,
    path: str,
    snapshot: dict[str, str] | None = None,
) -> Case:
    raw = {
        **fakeshop_raw,
        "origin": {"repository": str(repository), "commit": commit, "path": path},
        "snapshot": snapshot or {"kind": "content-sha256", "value": PINNED_HASH},
    }
    return Case(id="fakeshop", answers=AnswerFile.model_validate(raw))
