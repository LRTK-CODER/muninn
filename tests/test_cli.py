from typer.testing import CliRunner

from muninn.cli.app import app

runner = CliRunner()


def test_help_exits_zero_and_shows_usage() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "Usage: muninn" in result.output


def test_bare_invocation_exits_two_and_shows_usage() -> None:
    result = runner.invoke(app, [])

    assert result.exit_code == 2
    assert "Usage: muninn" in result.output
