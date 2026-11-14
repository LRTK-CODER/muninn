import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import provider_for
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.cli.common import local_time
from muninn.core.results import RESULT_SCHEMAS

runner = CliRunner()


@pytest.fixture
def zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "Asia/Seoul")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_local_time_shows_the_machine_zone_and_its_abbreviation(
    zone: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    moment = datetime(2026, 11, 15, 1, 23, 45, tzinfo=UTC)

    assert local_time(moment) == "2026-11-15 10:23 KST"

    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    assert local_time(moment) == "2026-11-14 20:23 EST"


def test_every_listing_shows_local_time(
    zone: None, muninn_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, schema in SCHEMAS.items():
        monkeypatch.setitem(RESULT_SCHEMAS, name, schema)
    store = LocalRunStore(muninn_home)
    create_project(store, tmp_path)
    flow = write_flow(tmp_path / "flow")
    started = runner.invoke(
        app,
        ["run", "start", "demo", "--flow", str(flow)],
        obj={"model_provider": provider_for(demo_model())},
    )
    [run] = store.list_runs()

    outputs = [
        started.stdout,
        runner.invoke(app, ["run", "list"]).stdout,
        runner.invoke(app, ["run", "show", run.id]).stdout,
        runner.invoke(app, ["project", "list"]).stdout,
    ]

    for output in outputs:
        assert " KST" in output
        assert "UTC" not in output
