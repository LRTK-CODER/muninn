from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from demo import create_project
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.cli.common import fail, visible

runner = CliRunner()

BIDI_CONTROLS = [
    "؜",
    "‎",
    "‏",
    "‪",
    "‫",
    "‬",
    "‭",
    "‮",
    "⁦",
    "⁧",
    "⁨",
    "⁩",
]


@pytest.mark.parametrize("control", BIDI_CONTROLS)
def test_a_bidirectional_control_character_is_written_out(control: str) -> None:
    shown = visible(f"safe{control}txt.exe")

    assert control not in shown
    assert shown == f"safe\\u{ord(control):04x}txt.exe"


def test_a_zero_width_joiner_in_an_emoji_is_left_alone() -> None:
    family = "\U0001f468‍\U0001f469‍\U0001f467"

    assert visible(family) == family


def test_control_characters_are_still_written_out_and_line_breaks_kept() -> None:
    assert visible("a\x1b[2Jb\n\tc") == "a\\x1b[2Jb\n\tc"


def test_fail_writes_out_the_control_characters_of_its_message() -> None:
    failing = typer.Typer()

    @failing.command()
    def main() -> None:
        fail("provider said: \x1bc\x07 done\nnext\tline")

    result = runner.invoke(failing, [])

    assert result.exit_code == 1
    assert "\x1b" not in result.stderr
    assert "\x07" not in result.stderr
    assert result.stderr == "error: provider said: \\x1bc\\x07 done\nnext\tline\n"


def test_a_command_that_fails_with_a_flow_path_holding_control_characters_writes_them_out(
    muninn_home: Path, tmp_path: Path
) -> None:
    create_project(LocalRunStore(muninn_home), tmp_path)
    broken = tmp_path / "flow\x1bc\x07.yaml"
    broken.write_text("nodes: [", encoding="utf-8")

    result = runner.invoke(app, ["run", "start", "demo", "--flow", str(broken)])

    assert result.exit_code == 1
    assert "\x1b" not in result.stderr
    assert "\x07" not in result.stderr
    assert "error: cannot read flow " in result.stderr
    assert "flow\\x1bc\\x07.yaml" in result.stderr
