import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from langchain_openai.chatgpt_oauth import _ChatGPTToken, _FileChatGPTOAuthTokenProvider
from typer.testing import CliRunner

from fake_codex import id_token
from muninn.adapters.codex import CodexAccount, auth_path
from muninn.cli import auth
from muninn.cli.app import app
from muninn.core.errors import LoginError

runner = CliRunner()


def log_in(home: Path) -> None:
    _FileChatGPTOAuthTokenProvider(path=auth_path(home)).save(
        _ChatGPTToken(
            access_token="SECRET-ACCESS",
            refresh_token="SECRET-REFRESH",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            account_id="acct-fake",
            plan_type="plus",
            id_token=id_token(),
        )
    )


def test_bare_auth_group_exits_two_and_lists_its_actions() -> None:
    result = runner.invoke(app, ["auth"])

    assert result.exit_code == 2
    assert "login" in result.output
    assert "status" in result.output
    assert "logout" in result.output


def test_status_says_when_nobody_is_logged_in() -> None:
    result = runner.invoke(app, ["auth", "status"])

    assert result.exit_code == 0
    assert "codex: not logged in. Run `muninn auth login codex`." in result.output


def test_status_shows_the_account_and_plan_but_no_token(muninn_home: Path) -> None:
    log_in(muninn_home)

    result = runner.invoke(app, ["auth", "status"])

    assert result.exit_code == 0
    assert "codex: logged in as dev@example.test (plan: plus)." in result.output
    for secret in ("SECRET-ACCESS", "SECRET-REFRESH", id_token()):
        assert secret not in result.output


def test_status_reports_a_corrupt_token_file(muninn_home: Path) -> None:
    auth_path(muninn_home).parent.mkdir(parents=True)
    auth_path(muninn_home).write_text(json.dumps({"access_token": "x"}))

    result = runner.invoke(app, ["auth", "status"])

    assert result.exit_code == 1
    assert "muninn auth logout" in result.output


def test_logout_deletes_the_token_file(muninn_home: Path) -> None:
    log_in(muninn_home)

    first = runner.invoke(app, ["auth", "logout"])
    second = runner.invoke(app, ["auth", "logout", "codex"])

    assert first.exit_code == 0
    assert "Logged out of codex" in first.output
    assert not auth_path(muninn_home).exists()
    assert second.exit_code == 0
    assert "Not logged in to codex." in second.output


def test_login_passes_the_browser_choice_and_reports_the_account(
    muninn_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[Path, bool]] = []

    def fake_login(home: Path, *, open_browser: bool) -> CodexAccount:
        calls.append((home, open_browser))
        return CodexAccount("dev@example.test", "plus", "acct-fake", datetime.now(UTC))

    monkeypatch.setattr(auth, "login_codex", fake_login)

    result = runner.invoke(app, ["auth", "login", "codex", "--no-browser"])

    assert result.exit_code == 0, result.output
    assert "http://localhost:1455" in result.output
    assert "Logged in to codex: dev@example.test (plan: plus)." in result.output
    assert calls == [(muninn_home, False)]


def test_login_failure_exits_one_with_the_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing_login(home: Path, *, open_browser: bool) -> CodexAccount:
        raise LoginError("Codex login failed: timed out")

    monkeypatch.setattr(auth, "login_codex", failing_login)

    result = runner.invoke(app, ["auth", "login", "codex"])

    assert result.exit_code == 1
    assert "error: Codex login failed: timed out" in result.output
