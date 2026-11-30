from datetime import UTC, datetime, timedelta

import pytest
from test_audit_kept_result import (
    AT_WORK,
    NOT_RESUMABLE,
    USAGE_LIMIT,
    assert_kept,
    output_then,
    raises,
)
from test_running_audit_nodes import Env
from test_running_audit_nodes import env as env

from fakes import provider_for
from muninn.cli import bench_scan
from muninn.cli.bench_scan import CaseScan, ScanResult, ScanSetup, scan_project
from muninn.core.errors import UsageLimitError
from muninn.core.models import RunStatus


def scanned_once(env: Env) -> CaseScan:
    setup = ScanSetup(
        store=env.store, provider=provider_for(env.model), flow=env.flow(), again=False
    )
    [only] = scan_project(setup, env.project)
    return only


def test_a_scan_stops_at_a_stopped_audit_that_kept_its_result_without_a_wait(
    env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(bench_scan, "sleep", sleeps.append)
    env.script.main = output_then(
        AT_WORK, raises(UsageLimitError(USAGE_LIMIT, datetime.now(UTC) + timedelta(days=5)))
    )

    scan = scanned_once(env)

    [run] = env.store.list_runs()
    assert_kept(env, run, "usage_limit_reached", USAGE_LIMIT, RunStatus.STOPPED)
    assert sleeps == [], "the scan waited for a run that cannot be resumed"
    assert scan.result is ScanResult.STOPPED
    assert scan.run_id == run.id
    assert (
        f"demo: run {run.id} was stopped and its audit kept its result, so it cannot be "
        "resumed. The scan stops here. The case needs a new run: bench scan with --again, "
        "or bench rerun with a new --as label."
    ) in capsys.readouterr().err


def test_a_later_scan_reports_a_run_that_kept_its_result_as_failed_and_goes_on(
    env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(bench_scan, "sleep", sleeps.append)
    env.script.main = output_then(AT_WORK, raises(UsageLimitError(USAGE_LIMIT)))
    run = env.start()
    assert_kept(env, run, "usage_limit_reached", USAGE_LIMIT, RunStatus.STOPPED)

    scan = scanned_once(env)

    assert scan.result is ScanResult.FAILED
    assert scan.result not in bench_scan.HALTS
    assert scan.run_id == run.id
    assert sleeps == []
    assert NOT_RESUMABLE.format(run=run.id) in " ".join(capsys.readouterr().err.split())


def test_a_scan_says_so_when_the_last_resume_is_the_first_to_keep_a_result(
    env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(bench_scan, "sleep", sleeps.append)
    limited = raises(UsageLimitError(USAGE_LIMIT))
    env.script.main = [
        *[limited] * (bench_scan.MAX_RESUMES),
        *output_then(AT_WORK, limited),
    ]

    scan = scanned_once(env)

    [run] = env.store.list_runs()
    assert_kept(env, run, "usage_limit_reached", USAGE_LIMIT, RunStatus.STOPPED)
    assert sleeps == [20 * 60] * bench_scan.MAX_RESUMES
    assert scan.result is ScanResult.STOPPED
    assert (
        f"demo: run {run.id} was stopped and its audit kept its result, so it cannot be "
        "resumed. The scan stops here. The case needs a new run: bench scan with --again, "
        "or bench rerun with a new --as label."
    ) in capsys.readouterr().err
