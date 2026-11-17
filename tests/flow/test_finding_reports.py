from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import BaseMessage

from demo import create_project
from fakes import ScriptedChatModel, provider_for, text
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.core.flow import load_flow
from muninn.core.models import Project, RunStatus
from muninn.flow.ports import StructuredOutput
from muninn.flow.runner import Engine
from sample_prices import sample_prices

V3 = "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"
V4 = "CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N"
PLACE = {"file": "api_views/users.py", "line": 1}

FLOW = """\
name: reports
model: codex:scripted
nodes:
  - id: vulnerabilities
    kind: agent
    prompt: prompts/vulnerabilities.md
    output: findings
  - id: report
    kind: agent
    prompt: prompts/report.md
    output: finding-reports
"""


def finding(title: str) -> dict[str, Any]:
    return {
        "title": title,
        "kind": "k",
        "cwe": 89,
        "location": PLACE,
        "endpoint": None,
        "reason": "r",
        "evidence": [PLACE],
    }


FINDINGS = {"findings": [finding("SQL injection"), finding("Open admin")]}


def written(number: int, title: str, **changes: Any) -> dict[str, Any]:
    report = {
        "finding": number,
        "title": title,
        "cvss_v3_1": V3,
        "cvss_v4_0": V4,
        "cvss_reason": "No login is needed.",
        "impact": "An attacker reads every user.",
        "reproduction": "GET /users/1",
        "remediation": "Bind user_id in users.py.",
    }
    return {**report, **changes}


GOOD = {"reports": [written(1, "SQL injection"), written(2, "Open admin")]}


@pytest.fixture(params=list(StructuredOutput))
def structured_output(request: pytest.FixtureRequest) -> StructuredOutput:
    output: StructuredOutput = request.param
    return output


class Env:
    def __init__(self, store: LocalRunStore, project: Project, flow: Path, engine: Engine) -> None:
        self.store, self.project, self.flow, self.engine = store, project, flow, engine
        self.seen: list[list[BaseMessage]] = []
        self.answers: list[dict[str, Any]] = []


@pytest.fixture
def env(muninn_home: Path, tmp_path: Path, structured_output: StructuredOutput) -> Iterator[Env]:
    directory = tmp_path / "flow"
    (directory / "prompts").mkdir(parents=True)
    for name in ("vulnerabilities", "report"):
        (directory / "prompts" / f"{name}.md").write_text(name.upper(), encoding="utf-8")
    (directory / "flow.yaml").write_text(FLOW, encoding="utf-8")
    store = LocalRunStore(muninn_home)
    holder: list[Env] = []

    def answer(messages: Sequence[BaseMessage]) -> dict[str, Any]:
        if messages[0].text == "VULNERABILITIES":
            return FINDINGS
        current = holder[0]
        current.seen.append(list(messages))
        return current.answers[min(len(current.seen), len(current.answers)) - 1]

    model = ScriptedChatModel(respond=lambda _: text("ok"), answer=answer)
    model.structured_output = structured_output
    with open_checkpointer(muninn_home) as saver:
        engine = Engine(store, provider_for(model), saver, prices=sample_prices())
        holder.append(Env(store, create_project(store, tmp_path), directory / "flow.yaml", engine))
        yield holder[0]


def run(env: Env, *answers: dict[str, Any]) -> str:
    env.answers = list(answers)
    finished = env.engine.start(env.project, load_flow(env.flow))
    assert finished.status is RunStatus.SUCCEEDED, finished.stop_reason
    return finished.id


@pytest.mark.parametrize(
    ("bad", "where", "said"),
    [
        (
            {"reports": [written(1, "SQL injection"), written(3, "Open admin")]},
            "reports[1].finding",
            "1 to 2",
        ),
        (
            {"reports": [written(1, "SQL injection"), written(2, "Another title")]},
            "reports[1].title",
            "'Open admin'",
        ),
        (
            {
                "reports": [
                    written(1, "SQL injection", cvss_v3_1="CVSS:3.1/AV:N"),
                    GOOD["reports"][1],
                ]
            },
            "reports[0].cvss_v3_1",
            "missing base metrics",
        ),
        (
            {"reports": [written(1, "SQL injection")]},
            "reports",
            "findings 2 have no report",
        ),
    ],
    ids=["wrong number", "wrong title", "invalid vector", "missing report"],
)
def test_a_report_that_breaks_a_rule_goes_back_and_the_corrected_one_ends_the_node(
    env: Env, bad: dict[str, Any], where: str, said: str
) -> None:
    run_id = run(env, bad, GOOD)

    assert len(env.seen) == 2
    feedback = env.seen[1][-1].text
    assert f"{where}:" in feedback
    assert said in feedback
    assert env.store.read_node_result(run_id, "report") == {"schema": "finding-reports/1", **GOOD}
    assert env.store.read_node_issues(run_id, "report") == []


def test_a_report_still_wrong_after_two_reviews_is_kept_with_its_issue(env: Env) -> None:
    bad = {"reports": [written(1, "SQL injection")]}

    run_id = run(env, bad)

    assert len(env.seen) == 3
    [issue] = env.store.read_node_issues(run_id, "report")
    assert issue["where"] == "reports"
