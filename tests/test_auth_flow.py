import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from auth_model import FakeshopAuditor
from benchmark_support import BENCHMARK_DATA, FAKESHOP_SOURCE
from fakes import provider_for
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core.flow import BUNDLED_FLOWS
from muninn.core.models import NodeStatus, RunStatus
from muninn.core.results import EndpointAuth, Endpoints, Report

runner = CliRunner(env={"COLUMNS": "200"})


@pytest.fixture
def store(muninn_home: Path) -> LocalRunStore:
    return LocalRunStore(muninn_home)


def scan(flow: str) -> str:
    created = runner.invoke(
        app, ["project", "create", "fakeshop", "--source", str(FAKESHOP_SOURCE)]
    )
    assert created.exit_code == 0, created.output
    started = runner.invoke(
        app,
        ["run", "start", "fakeshop", "--flow", flow],
        obj={"model_provider": provider_for(FakeshopAuditor().model())},
    )
    assert started.exit_code == 0, started.output
    match = re.search(r"Run (\d{8}-\d{6}-[0-9a-f]{4}): succeeded", started.output)
    assert match, started.output
    return match.group(1)


def test_the_bundled_auth_flow_scans_a_project_and_the_benchmark_scores_it(
    store: LocalRunStore,
) -> None:
    run_id = scan("auth")

    scored = runner.invoke(app, ["bench", "run", "--data-root", str(BENCHMARK_DATA)])

    assert scored.exit_code == 0, scored.output
    assert run_id in scored.output
    assert "3/3 (100%)" in scored.output
    assert "not matched" not in scored.output
    assert "Warning" not in scored.output
    [run] = store.list_runs()
    assert (run.flow_name, run.status) == ("auth", RunStatus.SUCCEEDED)
    assert [n.status for n in store.list_node_runs(run_id)] == [NodeStatus.SUCCEEDED] * 3


def test_each_node_of_the_scan_leaves_a_result_in_its_schema(store: LocalRunStore) -> None:
    run_id = scan("auth")

    listed = Endpoints.from_json(store.read_node_result(run_id, "endpoints") or {})
    judged = EndpointAuth.from_json(store.read_node_result(run_id, "auth") or {})
    report = Report.from_json(store.read_node_result(run_id, "report") or {})

    assert len(listed.endpoints) == 7
    by_listed = {(item.method, item.path): item for item in listed.endpoints}
    detail = by_listed[("GET", "/products/{productId}")]
    assert [(p.name, p.location, p.type, p.required) for p in detail.parameters] == [
        ("productId", "path", "string", True)
    ]
    assert by_listed[("POST", "/products")].request_body is not None
    assert by_listed[("GET", "/products")].request_body is None
    by_route = {(item.method, item.path): item for item in judged.endpoints}
    assert by_route[("POST", "/products")].access == "authenticated"
    assert by_route[("POST", "/products")].evidence[0].file.startswith("shop/")
    assert by_route[("GET", "/admin/stats")].access == "unknown"
    assert by_route[("GET", "/products")].access == "public"
    assert {item.found_by for item in judged.endpoints} == {"agent"}
    assert report.text == "7 endpoints, 4 public."


def test_the_auth_node_receives_the_parameters_as_context(store: LocalRunStore) -> None:
    run_id = scan("auth")

    context = store.read_messages(run_id, "auth")[1]["content"]

    assert '"schema": "endpoints/2"' in context
    assert '"in": "path"' in context
    assert '"summary": "Serves GET /products/{productId}."' in context


def test_the_flow_can_also_be_named_by_its_file(store: LocalRunStore) -> None:
    run_id = scan(str(BUNDLED_FLOWS / "auth" / "flow.yaml"))

    assert store.get_run(run_id).flow_name == "auth"
