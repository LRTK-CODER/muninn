from hashlib import sha256

from muninn.core.flow import AgentNode, Flow, flow_differences, flow_digest


def node(
    node_id: str,
    prompt: str = "PROMPT",
    *,
    repeat: int = 1,
    model: str | None = None,
    tools: tuple[str, ...] = (),
) -> AgentNode:
    return AgentNode.model_validate(
        {
            "id": node_id,
            "kind": "agent",
            "prompt": prompt,
            "output": "findings",
            "repeat": repeat,
            "model": model,
            "tools": list(tools),
        }
    )


def flow(*nodes: AgentNode, name: str = "detect", model: str = "codex:luna") -> Flow:
    return Flow(name=name, model=model, nodes=list(nodes) or [node("vulnerabilities")])


def test_the_digest_is_the_hash_of_the_stored_text_and_follows_every_change() -> None:
    base = flow(node("vulnerabilities"))

    assert flow_digest(base) == sha256(base.model_dump_json(indent=2).encode()).hexdigest()
    assert flow_digest(base) == flow_digest(flow(node("vulnerabilities")))
    assert flow_digest(base) != flow_digest(flow(node("vulnerabilities", "OTHER")))
    assert flow_digest(base) != flow_digest(flow(node("vulnerabilities", repeat=2)))


def test_the_same_flow_has_no_difference() -> None:
    assert flow_differences(flow(node("a"), node("b")), flow(node("a"), node("b"))) == []


def test_a_changed_prompt_is_named_without_its_text() -> None:
    differences = flow_differences(
        flow(node("vulnerabilities", "SECRET OLD")), flow(node("vulnerabilities", "SECRET NEW"))
    )

    assert differences == ["vulnerabilities: prompt changed"]


def test_a_changed_repeat_shows_both_values() -> None:
    differences = flow_differences(
        flow(node("vulnerabilities")), flow(node("vulnerabilities", repeat=2))
    )

    assert differences == ["vulnerabilities: repeat 1 -> 2"]


def test_a_node_model_is_compared_as_the_model_the_node_resolves_to() -> None:
    old = flow(node("a", model="codex:old"), node("b"), model="codex:flow-old")
    new = flow(node("a", model="codex:new"), node("b"), model="codex:flow-new")

    assert flow_differences(old, new) == [
        "a: model codex:old -> codex:new",
        "b: model codex:flow-old -> codex:flow-new",
    ]


def test_pinning_the_model_a_node_already_resolves_to_is_not_a_difference() -> None:
    old = flow(node("a"), model="codex:flow")
    new = flow(node("a", model="codex:flow"), model="codex:flow")

    assert flow_differences(old, new) == []


def test_a_changed_tool_list_is_named() -> None:
    differences = flow_differences(
        flow(node("a", tools=("grep",))), flow(node("a", tools=("grep", "read_file")))
    )

    assert differences == ["a: tools grep -> grep, read_file"]


def test_an_added_node_and_a_removed_node_are_named() -> None:
    old = flow(node("a"), node("b"))
    new = flow(node("a"), node("c"))

    assert flow_differences(old, new) == ["node b removed", "node c added"]


def test_a_stored_text_that_omits_repeat_compares_as_repeat_one() -> None:
    stored = Flow.model_validate_json(
        '{"name": "detect", "model": "codex:luna", "nodes": [{"id": "vulnerabilities", '
        '"kind": "agent", "prompt": "PROMPT", "tools": [], "output": "findings", "model": null}]}'
    )

    assert flow_differences(stored, flow(node("vulnerabilities"))) == []
    assert flow_differences(stored, flow(node("vulnerabilities", repeat=2))) == [
        "vulnerabilities: repeat 1 -> 2"
    ]
