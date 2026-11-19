import json
import shutil
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from benchmarks.scoring.answers import AnswerFile, Case
from benchmarks.scoring.vulnerabilities import VulnerabilityCase, parse_vulnerability_answers
from muninn.adapters.run_store import LocalRunStore
from muninn.core.models import Billing, NodeRun, NodeStatus, Project, Run, RunStatus
from muninn.core.results import (
    CONTROL_NAMES,
    AuthenticatedEndpoint,
    ControlledEndpoint,
    EndpointAuth,
    EndpointControls,
    Finding,
    Findings,
)

BENCHMARK_DATA = Path(__file__).resolve().parent / "data" / "benchmark"
FAKESHOP_ANSWERS = BENCHMARK_DATA / "dev" / "answers" / "fakeshop.json"
FAKESHOP_SOURCE = BENCHMARK_DATA / "sources" / "fakeshop"
FAKESHOP_AUTHORIZATION = BENCHMARK_DATA / "dev" / "authorization" / "fakeshop.json"
FAKESHOP_VULNERABILITIES = BENCHMARK_DATA / "dev" / "vulnerabilities" / "fakeshop.json"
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
    flow_name: str = "simple",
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
            flow_name=flow_name,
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


def finding(
    file: str, line: int, cwe: int = 89, kind: str = "sql_injection", title: str = "A finding"
) -> Finding:
    return Finding.model_validate(
        {
            "title": title,
            "kind": kind,
            "cwe": cwe,
            "location": {"file": file, "line": line},
            "endpoint": None,
            "reason": "test",
            "evidence": [],
        }
    )


def record_findings_run(
    store: LocalRunStore,
    *,
    run_id: str,
    findings: tuple[Finding, ...] = (),
    project: str = "fakeshop",
    flow_name: str = "scan",
    minute: int = 0,
    status: RunStatus = RunStatus.SUCCEEDED,
    human_message: bool = False,
    note: str | None = None,
    with_result: bool = True,
    cost: float | None = 0.25,
    source_snapshot: str = FAKESHOP_SNAPSHOT,
) -> str:
    record_run(
        store,
        run_id=run_id,
        project=project,
        minute=minute,
        status=status,
        source_snapshot=source_snapshot,
        note=note,
        with_result=False,
        human_message=human_message,
        cost=cost,
        flow_name=flow_name,
    )
    store.save_node_run(
        NodeRun(
            run_id=run_id,
            node_id="vulnerabilities",
            position=3,
            kind="agent",
            status=NodeStatus.SUCCEEDED,
            input_tokens=1000,
            output_tokens=100,
            billing=Billing.SUBSCRIPTION,
            cost_usd=cost,
        )
    )
    store.append_message(run_id, "vulnerabilities", {"role": "assistant", "content": "done"})
    if with_result:
        store.write_node_result(
            run_id, "vulnerabilities", Findings(findings=list(findings)).to_json()
        )
    return run_id


def controlled(
    method: str,
    path: str,
    *,
    login: str = "present",
    ownership: str = "not_applicable",
    role: str = "not_applicable",
) -> ControlledEndpoint:
    verdicts = dict.fromkeys(CONTROL_NAMES, "not_applicable") | {
        "login": login,
        "ownership": ownership,
        "role": role,
    }
    return ControlledEndpoint.model_validate(
        {
            "method": method,
            "path": path,
            "kinds": ["read"],
            "controls": {name: {"verdict": v, "evidence": []} for name, v in verdicts.items()},
        }
    )


def record_controls_run(
    store: LocalRunStore,
    *,
    run_id: str,
    endpoints: tuple[ControlledEndpoint, ...] = (),
    project: str = "fakeshop",
    flow_name: str = "authorize",
    minute: int = 0,
    human_message: bool = False,
    note: str | None = None,
    with_result: bool = True,
    source_snapshot: str = FAKESHOP_SNAPSHOT,
) -> str:
    record_run(
        store,
        run_id=run_id,
        project=project,
        minute=minute,
        with_result=False,
        human_message=human_message,
        note=note,
        flow_name=flow_name,
        source_snapshot=source_snapshot,
    )
    store.save_node_run(
        NodeRun(
            run_id=run_id,
            node_id="controls",
            position=3,
            kind="agent",
            status=NodeStatus.SUCCEEDED,
            input_tokens=1000,
            output_tokens=100,
            billing=Billing.SUBSCRIPTION,
            cost_usd=0.25,
        )
    )
    store.append_message(run_id, "controls", {"role": "assistant", "content": "done"})
    if with_result:
        store.write_node_result(
            run_id, "controls", EndpointControls(endpoints=list(endpoints)).to_json()
        )
    return run_id


def entry(
    entry_id: str,
    file: str = "app.py",
    start: int | None = 20,
    end: int | None = None,
    *,
    cwes: tuple[str, ...] = ("CWE-89",),
    vulnerable: bool = True,
    **extra: Any,
) -> dict[str, Any]:
    location = {k: v for k, v in {"start_line": start, "end_line": end}.items() if v is not None}
    return {
        "id": entry_id,
        "is_vulnerable": vulnerable,
        "vulnerability_class": "sql_injection",
        "primary_cwe": cwes[0],
        "acceptable_cwes": list(cwes),
        "file": file,
        "location": location,
        **extra,
    }


def vulnerability_case(
    *entries: dict[str, Any], case_id: str = "app", model: str | None = None
) -> VulnerabilityCase:
    raw = {
        "repo_id": case_id,
        "repo_url": None,
        "commit_sha": None,
        "authorship_model": model,
        "findings": list(entries),
    }
    return VulnerabilityCase(id=case_id, answers=parse_vulnerability_answers(json.dumps(raw)))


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
