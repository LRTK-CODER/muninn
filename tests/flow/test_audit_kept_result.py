from test_running_audit_nodes import Env, three_spawns, valid_output_writes
from test_running_audit_nodes import env as env
from typer.testing import CliRunner

from muninn.cli.app import app
from muninn.core.models import RunStatus
from muninn.core.results import AuditOutput

runner_cli = CliRunner()


def test_run_show_prints_what_stopped_an_incomplete_audit_under_its_line(env: Env) -> None:
    env.script.main = [three_spawns, lambda messages: valid_output_writes(hunter=False)]
    run = env.start()
    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    kept = AuditOutput.from_json(saved).model_copy(
        update={
            "run_status": "incomplete",
            "incomplete_reason": "model_call_failed",
            "stopped_by": "API call failed\x1b[2J",
        }
    )
    env.store.write_node_result(run.id, "audit", kept.to_json())

    shown = runner_cli.invoke(app, ["run", "show", run.id])

    assert shown.exit_code == 0, shown.output
    assert shown.output.splitlines()[:3] == [
        "Audit node audit ended incomplete: model_call_failed",
        "  stopped by: API call failed\\x1b[2J",
        f"Run {run.id}: succeeded",
    ]


def test_run_show_prints_no_stopped_by_line_when_the_audit_ended_on_its_own(env: Env) -> None:
    env.script.main = [three_spawns, lambda messages: valid_output_writes(hunter=False)]
    run = env.start()

    shown = runner_cli.invoke(app, ["run", "show", run.id])

    assert "stopped by" not in shown.output
