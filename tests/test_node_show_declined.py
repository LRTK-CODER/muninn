from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from fakes import ScriptedChatModel
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from test_run_cli import _demo_schemas as _demo_schemas
from test_run_cli import flow as flow
from test_run_cli import model as model
from test_run_cli import run_id_in, start
from test_run_cli import store as store

runner = CliRunner()


def declined_line(category: str | None, explanation: str | None) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": "",
        "declined": {"source": "agent", "category": category, "explanation": explanation},
        "at": "2026-11-30T09:00:00+00:00",
    }


def shown_after(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel, line: dict[str, Any]
) -> str:
    run_id = run_id_in(start(flow, model))
    store.append_message(run_id, "list", line)
    shown = runner.invoke(app, ["node", "show", run_id, "list"])
    assert shown.exit_code == 0, shown.output
    return shown.output


def test_node_show_prints_the_category_and_the_explanation_of_a_declined_reply(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    output = shown_after(store, flow, model, declined_line("cyber", "Declined by a classifier."))

    assert "[assistant]\n  declined (category cyber): Declined by a classifier." in output


def test_node_show_prints_a_declined_reply_that_has_no_category_or_no_explanation(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    only_explanation = shown_after(store, flow, model, declined_line(None, "Not allowed."))

    assert "  declined: Not allowed." in only_explanation


def test_node_show_prints_the_word_declined_for_a_reply_with_no_stop_details(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    output = shown_after(store, flow, model, declined_line(None, None))

    assert output.rstrip().splitlines()[-1] == "  declined"


def test_node_show_writes_out_the_control_characters_of_a_declined_explanation(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    output = shown_after(store, flow, model, declined_line("cyber", "no\x9b2Jthanks"))

    assert "\x9b" not in output
    assert "declined (category cyber): no\\x9b2Jthanks" in output


@pytest.mark.usefixtures("_demo_schemas")
def test_node_show_prints_the_other_lines_of_a_conversation_as_before(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    run_id = run_id_in(start(flow, model))

    shown = runner.invoke(app, ["node", "show", run_id, "list"])

    assert "[system] LIST" in shown.output
    assert "declined" not in shown.output
