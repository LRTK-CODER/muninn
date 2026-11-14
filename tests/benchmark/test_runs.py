from pathlib import Path

import pytest

from benchmark_support import ONE_OF_THREE_PUBLIC, claim, record_run
from benchmarks.scoring.answers import Case
from benchmarks.scoring.runs import (
    RunNotScorableError,
    check_scorable,
    human_nodes,
    latest_scorable_run,
    scorable_result,
)
from muninn.adapters.run_store import LocalRunStore
from muninn.core.models import RunStatus

FIRST = "20261114-153000-aaaa"
SECOND = "20261114-153100-bbbb"
THIRD = "20261114-153200-cccc"


@pytest.fixture
def store(muninn_home: Path) -> LocalRunStore:
    return LocalRunStore(muninn_home)


def test_the_last_node_with_an_endpoint_auth_result_is_scored(store: LocalRunStore) -> None:
    record_run(store, run_id=FIRST, claims=(claim("GET", "/health", "authenticated"),))
    later = {"schema": "endpoint-auth/1", "endpoints": []}
    store.write_node_result(FIRST, "report", later)

    assert scorable_result(store, FIRST).endpoints == []


def test_nodes_with_other_schemas_are_not_scored(store: LocalRunStore) -> None:
    record_run(store, run_id=FIRST, with_result=False)
    store.write_node_result(FIRST, "report", {"schema": "summary/1", "text": "ok"})

    with pytest.raises(RunNotScorableError, match="no endpoint-auth/1 result"):
        scorable_result(store, FIRST)


def test_an_unreadable_result_is_reported_with_its_node(store: LocalRunStore) -> None:
    record_run(store, run_id=FIRST, with_result=False)
    store.write_node_result(FIRST, "auth", {"schema": "endpoint-auth/1", "endpoints": "none"})

    with pytest.raises(RunNotScorableError, match=r"node 'auth' of run .* invalid result"):
        scorable_result(store, FIRST)


def test_a_persons_line_in_any_node_marks_the_run_as_human_touched(store: LocalRunStore) -> None:
    record_run(store, run_id=FIRST)
    record_run(store, run_id=SECOND, human_message=True)

    assert human_nodes(store, FIRST) == []
    assert human_nodes(store, SECOND) == ["list"]
    with pytest.raises(RunNotScorableError, match="human message in list"):
        check_scorable(store, store.get_run(SECOND))


def test_a_run_that_is_still_going_is_not_scored(store: LocalRunStore) -> None:
    record_run(store, run_id=FIRST, status=RunStatus.RUNNING)

    with pytest.raises(RunNotScorableError, match="still running"):
        check_scorable(store, store.get_run(FIRST))


def test_a_failed_run_with_an_auth_result_still_counts(store: LocalRunStore) -> None:
    record_run(store, run_id=FIRST, status=RunStatus.FAILED)

    assert check_scorable(store, store.get_run(FIRST)).run.id == FIRST


def test_the_latest_run_that_can_be_scored_wins_and_skipped_runs_are_listed(
    store: LocalRunStore, fakeshop: Case
) -> None:
    record_run(store, run_id=FIRST, minute=0, claims=ONE_OF_THREE_PUBLIC)
    record_run(store, run_id=SECOND, minute=1)
    record_run(store, run_id=THIRD, minute=2, human_message=True)

    found, skipped = latest_scorable_run(store, fakeshop)

    assert found is not None
    assert found.run.id == SECOND
    assert [skip.run_id for skip in skipped] == [THIRD]
    assert "human message" in skipped[0].reason


def test_a_project_without_runs_has_nothing_to_score(store: LocalRunStore, fakeshop: Case) -> None:
    assert latest_scorable_run(store, fakeshop) == (None, [])
