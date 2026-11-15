import json
import stat
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from langchain_openai.chatgpt_oauth import _ChatGPTToken, _FileChatGPTOAuthTokenProvider
from typer.testing import CliRunner, Result

from fake_codex import (
    FakeCodex,
    Reply,
    error_reply,
    fake_codex,
    id_token,
    text_reply,
    usage_headers,
    usage_limit_reply,
    with_headers,
)
from fakes import FakeProvider
from muninn.adapters.api_keys import api_keys_path
from muninn.adapters.codex import CodexAccount, CodexProvider, auth_path
from muninn.adapters.run_store import LocalRunStore
from muninn.cli import auth
from muninn.cli.app import app
from muninn.core.errors import LoginError
from muninn.core.flow import ModelSpec, load_flow, resolve_flow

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


@pytest.fixture
def server() -> Iterator[FakeCodex]:
    with fake_codex() as fake:
        yield fake


@pytest.fixture(autouse=True)
def seoul(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "Asia/Seoul")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def check(home: Path, server: FakeCodex, reply: Reply, *args: str) -> Result:
    log_in(home)
    server.replies.append(reply)
    provider = CodexProvider(home, http_client=server.client(), token_url=server.token_url)
    return runner.invoke(app, ["auth", "status", *args], obj={"model_provider": provider})


WITH_USAGE = usage_headers()
USAGE_LINE = "codex usage: 5h 63% (resets 03-18 02:46) · 7d 20% (resets 03-22 17:53)"


def test_status_shows_the_account_and_the_usage_read_by_one_call(
    muninn_home: Path, server: FakeCodex
) -> None:
    result = check(muninn_home, server, with_headers(text_reply("OK"), WITH_USAGE))

    assert result.exit_code == 0, result.output
    assert "codex: logged in as dev@example.test (plan: plus)." in result.output
    assert USAGE_LINE in result.output
    assert len(server.requests) == 1
    assert (
        server.payloads()[0]["model"] == ModelSpec.parse(load_flow(resolve_flow("auth")).model).name
    )
    for secret in ("SECRET-ACCESS", "SECRET-REFRESH", id_token(), "FAKE-ACCESS"):
        assert secret not in result.output
    assert LocalRunStore(muninn_home).list_runs() == []


def test_status_checks_with_the_model_it_is_given(muninn_home: Path, server: FakeCodex) -> None:
    result = check(
        muninn_home,
        server,
        with_headers(text_reply("OK"), WITH_USAGE),
        "--model",
        "codex:gpt-other",
    )

    assert result.exit_code == 0, result.output
    assert server.payloads()[0]["model"] == "gpt-other"


def test_status_rejects_a_model_that_is_not_provider_and_name(
    muninn_home: Path, server: FakeCodex
) -> None:
    result = check(muninn_home, server, text_reply("OK"), "--model", "gpt-other")

    assert result.exit_code == 1
    assert "must look like provider:model" in result.output
    assert server.requests == []


def test_status_without_usage_headers_says_it_is_not_reported(
    muninn_home: Path, server: FakeCodex
) -> None:
    result = check(muninn_home, server, text_reply("OK"))

    assert result.exit_code == 0, result.output
    assert "codex usage: not reported" in result.output


def test_status_still_shows_the_usage_when_the_limit_is_reached(
    muninn_home: Path, server: FakeCodex
) -> None:
    result = check(muninn_home, server, with_headers(usage_limit_reply(1_900_000_000), WITH_USAGE))

    assert result.exit_code == 0, result.output
    assert "usage limit reached" in result.output
    assert USAGE_LINE in result.output


def test_status_reports_a_failed_call_and_the_usage_if_known(
    muninn_home: Path, server: FakeCodex
) -> None:
    reply = with_headers(error_reply(500, {"message": "boom"}), WITH_USAGE)

    result = check(muninn_home, server, reply)

    assert result.exit_code == 1
    assert "codex: logged in as dev@example.test" in result.output
    assert USAGE_LINE in result.output
    assert "error: Codex returned status 500: boom" in result.output


def test_status_of_a_model_nobody_serves_fails_after_the_account_line(muninn_home: Path) -> None:
    log_in(muninn_home)
    provider = FakeProvider(unavailable="no model today")

    result = runner.invoke(app, ["auth", "status"], obj={"model_provider": provider})

    assert result.exit_code == 1
    assert "codex: logged in as" in result.output
    assert "error: no model today" in result.output


def test_status_help_says_the_check_spends_subscription_usage() -> None:
    result = runner.invoke(app, ["auth", "status", "--help"], terminal_width=200)

    assert "one call of subscription usage" in " ".join(result.output.split())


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


API_KEY = "sk-ant-api-fake-key-1"
OTHER_KEY = "sk-fake-openai-key-2"


def stored_keys(home: Path) -> dict[str, str]:
    result: dict[str, str] = json.loads(api_keys_path(home).read_text())
    return result


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
def test_login_saves_a_key_typed_with_hidden_input(muninn_home: Path, provider: str) -> None:
    result = runner.invoke(app, ["auth", "login", provider], input=f"{API_KEY}\n")

    assert result.exit_code == 0, result.output
    assert f"Saved the {provider} API key" in result.output
    assert stored_keys(muninn_home) == {provider: API_KEY}
    assert stat.S_IMODE(api_keys_path(muninn_home).stat().st_mode) == 0o600
    assert API_KEY not in result.output


def test_login_keeps_the_key_of_the_other_provider(muninn_home: Path) -> None:
    runner.invoke(app, ["auth", "login", "anthropic"], input=f"{API_KEY}\n")

    result = runner.invoke(app, ["auth", "login", "openai"], input=f"{OTHER_KEY}\n")

    assert result.exit_code == 0, result.output
    assert stored_keys(muninn_home) == {"anthropic": API_KEY, "openai": OTHER_KEY}


def test_login_does_not_take_the_key_as_an_argument(muninn_home: Path) -> None:
    result = runner.invoke(app, ["auth", "login", "openai", API_KEY])

    assert result.exit_code == 2
    assert not api_keys_path(muninn_home).exists()


@pytest.mark.parametrize("typed", ["\n", "   \n"])
def test_login_with_an_empty_key_writes_nothing(muninn_home: Path, typed: str) -> None:
    result = runner.invoke(app, ["auth", "login", "openai"], input=typed)

    assert result.exit_code == 1
    assert "error: the key is empty" in result.output
    assert not api_keys_path(muninn_home).exists()


@pytest.mark.parametrize("typed", [f"{API_KEY}{API_KEY}", f"{API_KEY} {API_KEY}"])
def test_login_refuses_a_value_pasted_twice(muninn_home: Path, typed: str) -> None:
    result = runner.invoke(app, ["auth", "login", "anthropic"], input=f"{typed}\n")

    assert result.exit_code == 1
    assert "more than one value" in result.output
    assert not api_keys_path(muninn_home).exists()
    assert API_KEY not in result.output


@pytest.mark.parametrize(("answer", "exit_code"), [("n", 1), ("y", 0)])
def test_login_asks_before_saving_a_value_without_the_api_key_prefix(
    muninn_home: Path, answer: str, exit_code: int
) -> None:
    result = runner.invoke(
        app, ["auth", "login", "anthropic"], input=f"sk-ant-usr-fake-token\n{answer}\n"
    )

    assert "starts with sk-ant-api" in result.output
    assert result.exit_code == exit_code
    assert api_keys_path(muninn_home).exists() is (exit_code == 0)


def test_login_reports_a_malformed_key_file_without_its_content(muninn_home: Path) -> None:
    api_keys_path(muninn_home).parent.mkdir(parents=True)
    api_keys_path(muninn_home).write_text('{"openai": {"k": "SECRET-IN-FILE"}}')

    result = runner.invoke(app, ["auth", "login", "openai"], input=f"{API_KEY}\n")

    assert result.exit_code == 1
    assert str(api_keys_path(muninn_home)) in result.output
    assert "SECRET-IN-FILE" not in result.output


def test_logout_removes_only_the_key_of_that_provider(muninn_home: Path) -> None:
    runner.invoke(app, ["auth", "login", "anthropic"], input=f"{API_KEY}\n")
    runner.invoke(app, ["auth", "login", "openai"], input=f"{OTHER_KEY}\n")

    first = runner.invoke(app, ["auth", "logout", "anthropic"])
    second = runner.invoke(app, ["auth", "logout", "anthropic"])
    last = runner.invoke(app, ["auth", "logout", "openai"])

    assert first.exit_code == 0
    assert "Logged out of anthropic" in first.output
    assert "No saved key for anthropic." in second.output
    assert "Logged out of openai" in last.output
    assert not api_keys_path(muninn_home).exists()


def test_logout_of_an_api_provider_leaves_the_codex_login_alone(muninn_home: Path) -> None:
    log_in(muninn_home)
    runner.invoke(app, ["auth", "login", "openai"], input=f"{API_KEY}\n")

    runner.invoke(app, ["auth", "logout", "openai"])

    assert auth_path(muninn_home).exists()


def test_codex_logout_leaves_the_saved_keys_alone(muninn_home: Path) -> None:
    log_in(muninn_home)
    runner.invoke(app, ["auth", "login", "openai"], input=f"{API_KEY}\n")

    runner.invoke(app, ["auth", "logout", "codex"])

    assert stored_keys(muninn_home) == {"openai": API_KEY}


def test_status_tells_where_each_key_comes_from_and_never_shows_it(
    muninn_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner.invoke(app, ["auth", "login", "anthropic"], input=f"{API_KEY}\n")
    monkeypatch.setenv("OPENAI_API_KEY", OTHER_KEY)

    result = runner.invoke(app, ["auth", "status"])

    assert result.exit_code == 0, result.output
    assert f"anthropic: key set ({api_keys_path(muninn_home)})" in result.output
    assert "openai: key set (environment variable OPENAI_API_KEY)" in result.output
    assert "codex: not logged in" in result.output
    for secret in (API_KEY, OTHER_KEY, API_KEY[:6], OTHER_KEY[:6]):
        assert secret not in result.output


def test_status_says_how_to_give_a_missing_key() -> None:
    result = runner.invoke(app, ["auth", "status"])

    assert result.exit_code == 0
    assert (
        "anthropic: no key. Set ANTHROPIC_API_KEY or run `muninn auth login anthropic`."
        in result.output
    )
    assert "openai: no key. Set OPENAI_API_KEY or run `muninn auth login openai`." in result.output


def test_status_names_the_environment_when_it_overrides_the_saved_key(
    muninn_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner.invoke(app, ["auth", "login", "openai"], input=f"{API_KEY}\n")
    monkeypatch.setenv("OPENAI_API_KEY", OTHER_KEY)

    result = runner.invoke(app, ["auth", "status"])

    assert "openai: key set (environment variable OPENAI_API_KEY)" in result.output


def test_status_reports_a_malformed_key_file_without_its_content(muninn_home: Path) -> None:
    api_keys_path(muninn_home).parent.mkdir(parents=True)
    api_keys_path(muninn_home).write_text("[SECRET-IN-FILE")

    result = runner.invoke(app, ["auth", "status"])

    assert result.exit_code == 1
    assert str(api_keys_path(muninn_home)) in result.output
    assert "SECRET-IN-FILE" not in result.output


def test_status_still_checks_codex_usage_next_to_the_key_lines(
    muninn_home: Path, server: FakeCodex
) -> None:
    result = check(muninn_home, server, with_headers(text_reply("OK"), WITH_USAGE))

    assert "anthropic: no key" in result.output
    assert "codex: logged in as dev@example.test" in result.output
    assert USAGE_LINE in result.output
