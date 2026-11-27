import shutil
from collections.abc import Iterator
from typing import Any

import pytest

from closing.closing_support import (
    AGENT_TASK_END,
    CHECKOUT,
    HUNTING_MINUTES,
    INCOMPLETE_REASON,
    OPEN_WORK_REASON,
    PROJECT,
    Bookkeeping,
    CheckoutBefore,
    Flows,
    NoNode,
    Pool,
    Started,
    auditor,
    bookkeeping_auditor,
    digest,
    git_status,
    hunting_limit_auditor,
    open_work_auditor,
    sql,
    text_reply,
)
from muninn.core.skills import skill_path


@pytest.fixture(scope="package")
def checkout_before() -> CheckoutBefore:
    return CheckoutBefore(git_status(), digest(skill_path("security-audit")))


@pytest.fixture(scope="package")
def flows(tmp_path_factory: pytest.TempPathFactory) -> Flows:
    base = tmp_path_factory.mktemp("closing-flows")
    flow_dir, agent_dir, hunting_dir = base / "flow", base / "flow-agent", base / "flow-hunting"
    shutil.copytree(CHECKOUT / "src" / "muninn" / "flows" / "audit", flow_dir)
    bundled = flow_dir / "flow.yaml"
    text = bundled.read_text(encoding="utf-8")
    assert text.count("codex:gpt-6-luna") == 2, text
    assert text.count("bookkeeping: muninn") == 1, text
    assert text.count("hunting_minutes: 10\n") == 1, text
    text = text.replace("codex:gpt-6-luna", "openai:gpt-6-luna")
    bundled.write_text(text, encoding="utf-8")

    shutil.copytree(flow_dir, agent_dir)
    agent_text = text.replace("bookkeeping: muninn", "bookkeeping: agent")
    agent_text = agent_text.replace("    hunting_minutes: 10\n", "")
    (agent_dir / "flow.yaml").write_text(agent_text, encoding="utf-8")
    bundled_task = (flow_dir / "task.md").read_text(encoding="utf-8").splitlines(keepends=True)
    assert bundled_task[-9].startswith("- muninn keeps /output/coverage-ledger.json"), bundled_task[
        -9
    ]
    task = "".join(bundled_task[:-9]) + AGENT_TASK_END
    (agent_dir / "task.md").write_text(task, encoding="utf-8")

    shutil.copytree(flow_dir, hunting_dir)
    limited = text.replace("hunting_minutes: 10\n", f"hunting_minutes: {HUNTING_MINUTES}\n")
    (hunting_dir / "flow.yaml").write_text(limited, encoding="utf-8")
    return Flows(bundled, agent_dir / "flow.yaml", hunting_dir / "flow.yaml", task)


@pytest.fixture(scope="package")
def pool(
    tmp_path_factory: pytest.TempPathFactory, checkout_before: CheckoutBefore, flows: Flows
) -> Iterator[Pool]:
    made = Pool(tmp_path_factory.mktemp("closing-homes"), checkout_before, flows)
    with made.stack:
        yield made


@pytest.fixture(scope="package")
def complete_audit(pool: Pool) -> Started:
    scratch = pool.new("complete")
    return scratch.start(
        "--budget", "5", script=auditor({"run_status": "complete"}), flow=pool.flows.agent
    )


@pytest.fixture(scope="package")
def corrected_audit(pool: Pool) -> Started:
    scratch = pool.new("corrected")
    script = auditor(None, {"run_status": "complete"})
    return scratch.start(script=script, flow=pool.flows.agent)


@pytest.fixture(scope="package")
def late_agent_audit(pool: Pool) -> Started:
    scratch = pool.new("late-agent")
    script = auditor({"run_status": "complete"}, late_agent=True)
    return scratch.start(script=script, flow=pool.flows.agent)


@pytest.fixture(scope="package")
def capped_audit(pool: Pool) -> Started:
    scratch = pool.new("capped")
    script = auditor({"run_status": "complete"})
    return scratch.start("--budget", "0.000001", script=script, flow=pool.flows.agent)


@pytest.fixture(scope="package")
def incomplete_audit(pool: Pool) -> Started:
    scratch = pool.new("incomplete")
    script = auditor({"run_status": "incomplete", "incomplete_reason": INCOMPLETE_REASON})
    return scratch.start(script=script, flow=pool.flows.agent)


@pytest.fixture(scope="package")
def open_work_audit(pool: Pool) -> Started:
    scratch = pool.new("open-work")
    return scratch.start(script=open_work_auditor(OPEN_WORK_REASON), flow=pool.flows.agent)


@pytest.fixture(scope="package")
def stale_report_audit(pool: Pool) -> Started:
    scratch = pool.new("stale-report")
    script = open_work_auditor(OPEN_WORK_REASON, report_with_work=False)
    return scratch.start(script=script, flow=pool.flows.agent)


@pytest.fixture(scope="package")
def without_node(pool: Pool) -> NoNode:
    scratch = pool.new("without-node")
    empty_path = scratch.root / "empty-path"
    empty_path.mkdir()
    runs_before = sql(scratch.home, "SELECT COUNT(*) FROM runs")[0][0]
    requests_before = len(scratch.fake.requests)
    scratch.fake.script = lambda payload: text_reply("The audit is finished.")
    done = scratch.run(
        "run",
        "start",
        PROJECT,
        "--flow",
        str(pool.flows.agent),
        env={**scratch.env, "PATH": str(empty_path)},
    )
    return NoNode(
        done,
        len(scratch.fake.requests) - requests_before,
        runs_before,
        sql(scratch.home, "SELECT COUNT(*) FROM runs")[0][0],
    )


@pytest.fixture(scope="package")
def bookkeeping_audit(pool: Pool) -> Bookkeeping:
    scratch = pool.new("bookkeeping")
    seen: dict[str, Any] = {}
    script = bookkeeping_auditor(scratch.home, seen)
    started = scratch.start("--budget", "5", script=script, flow=pool.flows.bundled)
    return Bookkeeping(started, seen)


@pytest.fixture(scope="package")
def hunting_audit(pool: Pool) -> Started:
    scratch = pool.new("hunting")
    return scratch.start("--budget", "5", script=hunting_limit_auditor(), flow=pool.flows.hunting)
