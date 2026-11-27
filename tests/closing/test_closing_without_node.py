from closing.closing_support import NoNode, said


def test_12_without_node_the_command_exits_1_names_node_and_records_nothing(
    without_node: NoNode,
) -> None:
    done = without_node.done
    assert done.code == 1, said(
        "12 exit 1, the message names Node.js", (done.code, done.said[:300])
    )
    assert "Node.js" in done.said, said(
        "12 exit 1, the message names Node.js", (done.code, done.said[:300])
    )
    assert without_node.requests == 0, said("12 no model request", without_node.requests)
    assert without_node.runs_after == without_node.runs_before, said(
        "12 no run recorded", (without_node.runs_before, without_node.runs_after)
    )
