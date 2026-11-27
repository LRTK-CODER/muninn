from pathlib import Path

import yaml

from devgates.rule import option_value

SUBSCRIPTION_PROVIDER = "codex"
EVERY_PROVIDER = frozenset({SUBSCRIPTION_PROVIDER, "openai", "anthropic"})
DEFAULT_BENCH_FLOW = "detect"
BUNDLED = Path("src") / "muninn" / "flows"


class FlowError(Exception):
    pass


def flow_reference(arguments: tuple[str, ...]) -> str | None:
    """The flow a muninn command runs, as its --flow says. A bench command without one runs the
    default scan flow. For a command that takes its flow from a stored run, there is none."""
    given = option_value(arguments, "--flow")
    if given is not None:
        return given
    if arguments[:1] == ("bench",) and arguments[1:2] in (("scan",), ("rerun",)):
        return DEFAULT_BENCH_FLOW
    return None


def providers_in(flow_text: str) -> frozenset[str]:
    """The providers of the models a flow names: its own, each node's and each node's subagents'."""
    data = yaml.safe_load(flow_text)
    if not isinstance(data, dict):
        raise FlowError("the flow file is not a mapping.")
    models: list[object] = [data.get("model")]
    nodes = data.get("nodes", [])
    if isinstance(nodes, list):
        for node in nodes:
            if isinstance(node, dict):
                models += [node.get("model"), node.get("subagent_model")]
    return frozenset(
        model.split(":", 1)[0] for model in models if isinstance(model, str) and ":" in model
    )


def providers_of(arguments: tuple[str, ...], checkout: Path) -> frozenset[str]:
    """The providers a command may call. When its flow cannot be known, every provider counts."""
    reference = flow_reference(arguments)
    if reference is None:
        return EVERY_PROVIDER
    path = checkout / reference
    if not path.is_file():
        path = checkout / BUNDLED / reference / "flow.yaml"
    try:
        found = providers_in(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError, FlowError) as error:
        raise FlowError(f"cannot read the flow {reference!r} in {checkout}: {error}") from error
    if not found:
        raise FlowError(f"the flow {reference!r} names no model, so its billing is unknown.")
    return found


def api_providers(providers: frozenset[str]) -> frozenset[str]:
    return frozenset(provider for provider in providers if provider != SUBSCRIPTION_PROVIDER)
