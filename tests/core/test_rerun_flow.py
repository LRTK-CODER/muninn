from muninn.core.flow import AgentNode, Flow, flow_digest, rerun_flow


def node(
    node_id: str, prompt: str = "PROMPT", *, repeat: int = 1, model: str | None = None
) -> AgentNode:
    return AgentNode.model_validate(
        {
            "id": node_id,
            "kind": "agent",
            "prompt": prompt,
            "output": "findings",
            "repeat": repeat,
            "model": model,
        }
    )


def flow(*nodes: AgentNode, model: str = "codex:luna") -> Flow:
    return Flow(name="detect", model=model, nodes=list(nodes))


def test_a_rerun_flow_without_earlier_differences_is_the_new_flow() -> None:
    saved = flow(node("a"), node("b", "OLD"), node("c"))
    new = flow(node("a"), node("b", "NEW"), node("c", repeat=2))

    result = rerun_flow(saved, new, 1)

    assert result == new
    assert flow_digest(result) == flow_digest(new)


def test_the_nodes_before_the_start_keep_their_prompt_and_repeat_from_the_saved_flow() -> None:
    saved = flow(node("a", "OLD", repeat=1), node("b", "OLD"), node("c", "OLD"))
    new = flow(node("a", "NEW", repeat=2), node("b", "NEW"), node("c", "NEW", repeat=3))

    result = rerun_flow(saved, new, 2)

    assert result.nodes == [saved.nodes[0], saved.nodes[1], new.nodes[2]]


def test_a_flow_model_change_pins_the_old_model_on_copied_nodes_without_a_model_only() -> None:
    saved = flow(node("a"), node("b", model="codex:own"), node("c"), model="codex:old")
    new = flow(node("a"), node("b", model="codex:own"), node("c"), model="codex:new")

    result = rerun_flow(saved, new, 2)

    assert [each.model for each in result.agent_nodes] == ["codex:old", "codex:own", None]
    assert result.model == "codex:new"
