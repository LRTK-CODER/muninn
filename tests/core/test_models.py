import re
from datetime import UTC, datetime, timedelta, timezone

import pytest

from muninn.core.errors import InvalidIdentifierError
from muninn.core.models import NodeRun, NodeStatus, Project, Run, RunStatus, new_run_id

NOW = datetime(2026, 11, 14, 15, 30, 12, tzinfo=UTC)


@pytest.mark.parametrize("name", ["", "../escape", "a/b", ".hidden", "-dash", "x" * 65, "a b"])
def test_project_rejects_names_that_are_unsafe_as_directories(name: str) -> None:
    with pytest.raises(InvalidIdentifierError):
        Project(name=name, source="/src", source_snapshot="content-sha256:00", created_at=NOW)


@pytest.mark.parametrize("name", ["demo", "VAmPI", "vampi-2.0", "a_b"])
def test_project_accepts_ordinary_names(name: str) -> None:
    assert Project(name=name, source="/src", source_snapshot="s", created_at=NOW).name == name


def test_node_run_rejects_path_like_node_ids() -> None:
    with pytest.raises(InvalidIdentifierError):
        NodeRun(run_id="r", node_id="../x", position=0, kind="agent", status=NodeStatus.PENDING)


def test_run_id_is_utc_timestamp_plus_four_hex_digits() -> None:
    seoul = datetime(2026, 11, 15, 0, 30, 12, tzinfo=timezone(timedelta(hours=9)))

    assert re.fullmatch(r"20261114-153012-[0-9a-f]{4}", new_run_id(seoul))


def test_run_rejects_ids_not_made_by_new_run_id() -> None:
    with pytest.raises(InvalidIdentifierError):
        Run(
            id="../x",
            project="demo",
            flow_name="f",
            flow_sha256="0",
            source_snapshot="s",
            status=RunStatus.RUNNING,
            started_at=NOW,
        )
