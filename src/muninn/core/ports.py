from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Protocol

from muninn.core.models import JsonObject, NodeRun, Project, Run, SubagentRun
from muninn.core.spend import Payer, ProviderSpend


class SpendBook(Protocol):
    """What model replies billed to an API cost, shared by every command on this machine, and the
    cap of each provider. An amount of None is a reply whose cost is not known."""

    def capped_spend(self, provider: str) -> tuple[float, float] | None:
        """The cap of `provider` and the known amounts of its lines added up, read together and
        only when there is a cap. None when there is none."""
        ...

    def provider_spend(self, provider: str) -> ProviderSpend:
        """The cap and the amounts of `provider`, all from one read."""
        ...

    def add(self, payer: Payer, usd: float | None) -> None: ...

    def add_outside(self, provider: str, usd: float, note: str) -> None:
        """Write a line for money spent on `provider` that the book did not see."""
        ...

    def set_cap(self, provider: str, usd: float | None) -> None:
        """Set the cap of `provider`, or remove it with None."""
        ...

    def providers(self) -> dict[str, ProviderSpend]:
        """Every provider that has a cap or a line, by name."""
        ...

    def run_spent(self, run_id: str) -> float:
        """The known amounts of the lines of run `run_id` added up."""
        ...

    def snapshot(self, run_ids: Sequence[str]) -> tuple[dict[str, ProviderSpend], dict[str, float]]:
        """`providers()` and `run_spent()` of each run in `run_ids`, all from one read."""
        ...


class RunStore(Protocol):
    def source_dir(self, project: str) -> Path: ...

    def add_project(self, project: Project) -> None: ...

    def get_project(self, name: str) -> Project: ...

    def list_projects(self) -> list[Project]: ...

    def create_run(self, run: Run) -> None: ...

    def save_run(self, run: Run) -> None: ...

    def hold_run(self, run: Run) -> AbstractContextManager[None]: ...

    def read_run(self, run: Run) -> AbstractContextManager[None]: ...

    def get_run(self, run_id: str) -> Run: ...

    def list_runs(self, project: str | None = None) -> list[Run]: ...

    def save_node_run(self, node_run: NodeRun) -> None: ...

    def list_node_runs(self, run_id: str) -> list[NodeRun]: ...

    def write_node_result(
        self, run_id: str, node_id: str, result: Mapping[str, object]
    ) -> None: ...

    def read_node_result(self, run_id: str, node_id: str) -> JsonObject | None: ...

    def write_node_issues(
        self, run_id: str, node_id: str, issues: Sequence[Mapping[str, object]]
    ) -> None: ...

    def read_node_issues(self, run_id: str, node_id: str) -> list[JsonObject]: ...

    def write_node_exec(
        self, run_id: str, node_id: str, execution: Mapping[str, object]
    ) -> None: ...

    def read_node_exec(self, run_id: str, node_id: str) -> JsonObject | None: ...

    def write_node_stderr(self, run_id: str, node_id: str, text: str) -> None: ...

    def read_node_stderr(self, run_id: str, node_id: str) -> str | None: ...

    def append_message(self, run_id: str, node_id: str, message: Mapping[str, object]) -> None: ...

    def read_messages(self, run_id: str, node_id: str) -> list[JsonObject]: ...

    def append_subagent_message(
        self, run_id: str, node_id: str, number: int, message: Mapping[str, object]
    ) -> None:
        """Append one line to the conversation of sub-agent `number`. Each sub-agent's
        conversation is its own file, so sub-agents may append from their own threads."""
        ...

    def read_subagent_messages(self, run_id: str, node_id: str, number: int) -> list[JsonObject]:
        """The conversation of sub-agent `number`, empty when it has none."""
        ...

    def save_subagent(self, run_id: str, node_id: str, subagent: SubagentRun) -> None:
        """Write the record of a sub-agent, replacing an earlier one with its number."""
        ...

    def list_subagents(self, run_id: str, node_id: str) -> list[SubagentRun]:
        """The records of the node's sub-agents, by number."""
        ...

    def write_flow(self, run_id: str, text: str) -> None: ...

    def read_flow(self, run_id: str) -> str: ...

    def reset_node(self, run_id: str, node_id: str) -> None: ...

    def fresh_node_output(self, run_id: str, node_id: str) -> Path:
        """The node's output folder, emptied of anything an earlier start of the node left."""
        ...

    def node_handles(self, run_id: str, node_id: str) -> Path:
        """The file where muninn keeps the handles of the node's ledger units. It lies in the
        node's folder, outside the output folder, and is not there until the first handle."""
        ...

    def copy_node_handles(self, source: Path, run_id: str, node_id: str) -> None:
        """Copy the handle file `source` to the node's own."""
        ...

    def node_bookkeeping(self, run_id: str, node_id: str) -> Path:
        """The folder where muninn keeps what it remembers of the sub-agents of the node's audit:
        their replies and the candidates of the hunters. It lies in the node's folder, outside the
        output folder, and is not there until an audit that keeps its ledger first needs it."""
        ...

    def copy_node_bookkeeping(self, source: Path, run_id: str, node_id: str) -> None:
        """Copy the bookkeeping folder `source` to the node's own."""
        ...

    def node_output(self, run_id: str, node_id: str) -> Path | None:
        """The node's output folder, or None when the node has none."""
        ...

    def copy_node_output(self, source: Path, run_id: str, node_id: str) -> None:
        """Make `source` the node's output folder, as a copy."""
        ...
