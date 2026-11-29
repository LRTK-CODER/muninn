import json
from pathlib import Path

import pytest
from test_audit_nodes import FLOW, write_flow

from muninn.core.errors import FlowLoadError
from muninn.core.flow import (
    AuditNode,
    Flow,
    bundled_flow_names,
    flow_differences,
    flow_digest,
    flow_text,
    load_flow,
    resolve_flow,
)
from muninn.core.results import AuditOutput, HuntingLimit

KEPT = FLOW + "    bookkeeping: muninn\n"


def only_node(flow: Flow) -> AuditNode:
    [node] = flow.nodes
    assert isinstance(node, AuditNode)
    return node


def test_a_node_has_no_hunting_minutes_unless_the_flow_gives_them(tmp_path: Path) -> None:
    flow = load_flow(write_flow(tmp_path / "flow", KEPT))

    assert only_node(flow).hunting_minutes is None
    assert "hunting_minutes" not in json.loads(flow_text(flow))["nodes"][0]


@pytest.mark.parametrize("minutes", [10, 0.5, 1, 90])
def test_hunting_minutes_load_with_muninn_bookkeeping_and_are_part_of_the_stored_flow(
    tmp_path: Path, minutes: float
) -> None:
    plain = load_flow(write_flow(tmp_path / "plain", KEPT))
    limited = load_flow(
        write_flow(tmp_path / "limited", KEPT + f"    hunting_minutes: {minutes}\n")
    )

    assert only_node(limited).hunting_minutes == minutes
    assert json.loads(flow_text(limited))["nodes"][0]["hunting_minutes"] == minutes
    assert Flow.model_validate_json(flow_text(limited)) == limited
    assert flow_digest(limited) != flow_digest(plain)
    [difference] = flow_differences(plain, limited)
    assert difference.startswith("audit: hunting_minutes")


def test_hunting_minutes_without_muninn_bookkeeping_are_refused_naming_both_options(
    tmp_path: Path,
) -> None:
    with pytest.raises(FlowLoadError) as refused:
        load_flow(write_flow(tmp_path / "flow", FLOW + "    hunting_minutes: 10\n"))

    assert "hunting_minutes" in str(refused.value)
    assert "bookkeeping: muninn" in str(refused.value)


def test_hunting_minutes_with_agent_bookkeeping_are_refused(tmp_path: Path) -> None:
    text = FLOW + "    bookkeeping: agent\n    hunting_minutes: 10\n"

    with pytest.raises(FlowLoadError, match="bookkeeping: muninn"):
        load_flow(write_flow(tmp_path / "flow", text))


@pytest.mark.parametrize("value", [0, -1, -0.5, True, False, "'10'", ".nan", ".inf", "[]"])
def test_hunting_minutes_are_a_positive_finite_number(tmp_path: Path, value: object) -> None:
    text = KEPT + f"    hunting_minutes: {value if isinstance(value, str) else json.dumps(value)}\n"

    with pytest.raises(FlowLoadError, match=r"nodes\.0\.hunting_minutes"):
        load_flow(write_flow(tmp_path / "flow", text))


def test_only_the_bundled_audit_flow_sets_hunting_minutes() -> None:
    limits = {
        name: json.loads(flow_text(load_flow(resolve_flow(name)))) for name in bundled_flow_names()
    }

    for name, dump in limits.items():
        nodes_with_a_limit = [node for node in dump["nodes"] if "hunting_minutes" in node]
        assert bool(nodes_with_a_limit) == (name == "audit"), name
    assert only_node(load_flow(resolve_flow("audit"))).hunting_minutes == 10


def result(**extra: object) -> AuditOutput:
    return AuditOutput.model_validate(
        {
            "run_status": "complete",
            "incomplete_reason": None,
            "records": {},
            "subagents": 0,
            "ledger": None,
            "findings": None,
            "files": [],
            **extra,
        }
    )


def test_an_audit_result_without_a_limit_has_no_hunting_in_its_json() -> None:
    assert result().hunting is None
    assert "hunting" not in result().to_json()


def test_an_audit_result_keeps_the_hunting_limit_in_its_json() -> None:
    limit = HuntingLimit(minutes=10, reached=True, deferred_units=3, refused_hunters=1)

    saved = result(hunting=limit).to_json()

    assert saved["hunting"] == {
        "minutes": 10,
        "reached": True,
        "deferred_units": 3,
        "refused_hunters": 1,
    }
    assert AuditOutput.from_json(saved).hunting == limit


def test_a_node_has_agent_hunters_unless_the_flow_says_muninn(tmp_path: Path) -> None:
    flow = load_flow(write_flow(tmp_path / "flow", KEPT))

    assert only_node(flow).hunters == "agent"
    assert "hunters" not in json.loads(flow_text(flow))["nodes"][0]


def test_hunters_agent_is_the_same_flow_as_no_option(tmp_path: Path) -> None:
    plain = load_flow(write_flow(tmp_path / "plain", KEPT))
    named = load_flow(write_flow(tmp_path / "named", KEPT + "    hunters: agent\n"))

    assert flow_digest(named) == flow_digest(plain)
    assert flow_text(named) == flow_text(plain)


def test_hunters_muninn_load_with_muninn_bookkeeping_and_are_part_of_the_stored_flow(
    tmp_path: Path,
) -> None:
    plain = load_flow(write_flow(tmp_path / "plain", KEPT))
    started = load_flow(write_flow(tmp_path / "started", KEPT + "    hunters: muninn\n"))

    assert only_node(started).hunters == "muninn"
    assert json.loads(flow_text(started))["nodes"][0]["hunters"] == "muninn"
    assert Flow.model_validate_json(flow_text(started)) == started
    assert flow_digest(started) != flow_digest(plain)
    [difference] = flow_differences(plain, started)
    assert difference.startswith("audit: hunters")


@pytest.mark.parametrize("bookkeeping", ["", "    bookkeeping: agent\n"])
def test_hunters_muninn_without_muninn_bookkeeping_are_refused_naming_both_options(
    tmp_path: Path, bookkeeping: str
) -> None:
    with pytest.raises(FlowLoadError) as refused:
        load_flow(write_flow(tmp_path / "flow", FLOW + bookkeeping + "    hunters: muninn\n"))

    assert "hunters" in str(refused.value)
    assert "bookkeeping: muninn" in str(refused.value)


@pytest.mark.parametrize("value", ["other", "''", "true", "1", "[]"])
def test_hunters_are_agent_or_muninn(tmp_path: Path, value: str) -> None:
    with pytest.raises(FlowLoadError, match=r"nodes\.0\.hunters"):
        load_flow(write_flow(tmp_path / "flow", KEPT + f"    hunters: {value}\n"))


def test_no_bundled_flow_sets_hunters() -> None:
    for name in bundled_flow_names():
        dump = json.loads(flow_text(load_flow(resolve_flow(name))))
        assert all("hunters" not in node for node in dump["nodes"]), name


SECOND_NODE = """\
  - id: second
    kind: audit
    model: codex:gpt-6-luna
    skill: security-audit
    task: task.md
    bookkeeping: muninn
"""


def audit_nodes(flow: Flow) -> list[AuditNode]:
    nodes = [node for node in flow.nodes if isinstance(node, AuditNode)]
    assert len(nodes) == len(flow.nodes)
    return nodes


def test_an_option_value_sets_the_hunting_minutes_of_every_audit_node(tmp_path: Path) -> None:
    path = write_flow(tmp_path / "flow", KEPT + "    hunting_minutes: 10\n" + SECOND_NODE)

    flow = load_flow(path, hunting_minutes=3)

    assert [node.hunting_minutes for node in audit_nodes(flow)] == [3, 3]
    assert Flow.model_validate_json(flow_text(flow)) == flow
    assert [node.hunting_minutes for node in audit_nodes(load_flow(path))] == [10, None]


def test_an_option_value_leaves_everything_else_of_the_flow_as_the_file_says(
    tmp_path: Path,
) -> None:
    text = KEPT + "    hunting_minutes: 10\n    max_subagents: 6\n    hunters: muninn\n"
    path = write_flow(tmp_path / "flow", text)

    [changed] = flow_differences(load_flow(path), load_flow(path, hunting_minutes=2.5))

    assert changed.startswith("audit: hunting_minutes")
    assert [node.hunting_minutes for node in audit_nodes(load_flow(path, hunting_minutes=2.5))] == [
        2.5
    ]


def test_zero_takes_the_hunting_minutes_off_every_audit_node(tmp_path: Path) -> None:
    path = write_flow(tmp_path / "flow", KEPT + "    hunting_minutes: 10\n" + SECOND_NODE)

    flow = load_flow(path, hunting_minutes=0)

    assert [node.hunting_minutes for node in audit_nodes(flow)] == [None, None]
    assert all("hunting_minutes" not in node for node in json.loads(flow_text(flow))["nodes"])


def test_a_flow_with_the_option_zero_is_the_flow_of_a_file_that_never_had_the_key(
    tmp_path: Path,
) -> None:
    limited = write_flow(tmp_path / "limited", KEPT + "    hunting_minutes: 10\n")
    never = load_flow(write_flow(tmp_path / "never", KEPT))

    off = load_flow(limited, hunting_minutes=0)

    assert flow_text(off) == flow_text(never)
    assert flow_digest(off) == flow_digest(never)
    assert flow_differences(never, off) == []


def test_zero_on_a_flow_that_never_had_the_key_changes_nothing(tmp_path: Path) -> None:
    path = write_flow(tmp_path / "flow", KEPT + "    hunters: muninn\n")

    assert flow_text(load_flow(path, hunting_minutes=0)) == flow_text(load_flow(path))


@pytest.mark.parametrize("value", [-1.0, -0.5, float("nan"), float("inf"), float("-inf")])
def test_an_option_value_below_zero_or_not_finite_is_refused(tmp_path: Path, value: float) -> None:
    path = write_flow(tmp_path / "flow", KEPT)

    with pytest.raises(FlowLoadError) as refused:
        load_flow(path, hunting_minutes=value)

    assert str(refused.value) == (
        f"--hunting-minutes must be 0 or a number of minutes above 0, not {value}"
    )


@pytest.mark.parametrize("value", [0, 5])
def test_an_option_value_for_a_flow_without_an_audit_node_is_refused(value: float) -> None:
    with pytest.raises(FlowLoadError) as refused:
        load_flow(resolve_flow("detect"), hunting_minutes=value)

    assert str(refused.value) == "--hunting-minutes needs an audit node, and flow 'detect' has none"


def test_a_number_above_zero_for_a_node_with_agent_bookkeeping_is_refused(tmp_path: Path) -> None:
    path = write_flow(tmp_path / "flow", FLOW + "    bookkeeping: agent\n")

    with pytest.raises(FlowLoadError) as refused:
        load_flow(path, hunting_minutes=5)

    assert str(refused.value) == (
        "--hunting-minutes needs bookkeeping: muninn on audit node 'audit', because muninn can "
        "only defer the units it keeps; 0 turns the hunting time off"
    )


def test_zero_for_a_node_with_agent_bookkeeping_is_the_flow_of_the_file(tmp_path: Path) -> None:
    path = write_flow(tmp_path / "flow", FLOW + "    bookkeeping: agent\n")

    assert load_flow(path, hunting_minutes=0) == load_flow(path)


def test_the_bundled_audit_flow_with_zero_is_a_flow_without_a_hunting_time() -> None:
    off = load_flow(resolve_flow("audit"), hunting_minutes=0)
    kept = load_flow(resolve_flow("audit"), hunting_minutes=10)

    assert only_node(off).hunting_minutes is None
    assert flow_digest(off) != flow_digest(load_flow(resolve_flow("audit")))
    assert flow_digest(kept) == flow_digest(load_flow(resolve_flow("audit")))


AFTER_NODE = """\
  - id: findings
    kind: agent
    prompt: findings.md
    output: findings
"""


def agent_then_muninn_audits(tmp_path: Path) -> Path:
    return write_flow(tmp_path / "flow", FLOW + "    bookkeeping: agent\n" + SECOND_NODE)


def test_from_a_node_the_option_changes_and_checks_only_the_audit_nodes_from_it_on(
    tmp_path: Path,
) -> None:
    path = agent_then_muninn_audits(tmp_path)

    flow = load_flow(path, hunting_minutes=5, from_node="second")

    assert [node.hunting_minutes for node in audit_nodes(flow)] == [None, 5]
    assert flow.nodes[0] == load_flow(path).nodes[0]


def test_from_the_first_node_the_option_checks_every_audit_node(tmp_path: Path) -> None:
    path = agent_then_muninn_audits(tmp_path)

    with pytest.raises(FlowLoadError, match="audit node 'audit'"):
        load_flow(path, hunting_minutes=5, from_node="audit")


def test_zero_from_a_node_leaves_the_audit_nodes_before_it_as_the_file_says(
    tmp_path: Path,
) -> None:
    path = write_flow(tmp_path / "flow", KEPT + "    hunting_minutes: 10\n" + SECOND_NODE)

    flow = load_flow(path, hunting_minutes=0, from_node="second")

    assert [node.hunting_minutes for node in audit_nodes(flow)] == [10, None]


def test_from_a_node_after_the_last_audit_node_the_option_is_refused(tmp_path: Path) -> None:
    path = write_flow(tmp_path / "flow", KEPT + "    hunting_minutes: 10\n" + AFTER_NODE)
    (path.parent / "findings.md").write_text("List the findings.\n", encoding="utf-8")

    with pytest.raises(FlowLoadError) as refused:
        load_flow(path, hunting_minutes=5, from_node="findings")

    assert str(refused.value) == (
        "--hunting-minutes needs an audit node from 'findings' on, and flow 'audit' has none"
    )


def test_from_a_node_that_the_flow_does_not_have_the_option_changes_nothing(
    tmp_path: Path,
) -> None:
    path = agent_then_muninn_audits(tmp_path)

    assert load_flow(path, hunting_minutes=5, from_node="nope") == load_flow(path)


def test_from_a_node_the_option_still_refuses_a_value_that_is_no_limit(tmp_path: Path) -> None:
    path = agent_then_muninn_audits(tmp_path)

    with pytest.raises(FlowLoadError, match="must be 0 or a number of minutes above 0"):
        load_flow(path, hunting_minutes=-1, from_node="nope")
