from enum import StrEnum
from typing import Annotated

import typer

from muninn.adapters.codex import (
    CALLBACK_PORT,
    LOGIN_COMMAND,
    CodexAccount,
    codex_account,
    login_codex,
    logout_codex,
)
from muninn.adapters.paths import muninn_home
from muninn.cli.common import fail
from muninn.core.errors import LoginError

auth_app = typer.Typer(name="auth", help="Log in to model providers.", no_args_is_help=True)


class Provider(StrEnum):
    CODEX = "codex"


@auth_app.command("login")
def login(
    provider: Annotated[Provider, typer.Argument(help="Provider to log in to.")] = Provider.CODEX,
    *,
    browser: Annotated[
        bool, typer.Option(help="Open the sign-in page in a browser automatically.")
    ] = True,
) -> None:
    typer.echo(
        f"Sign in with your ChatGPT account. muninn listens on http://localhost:{CALLBACK_PORT} "
        "for the redirect, so open the URL below in a browser on this machine."
    )
    try:
        account = login_codex(muninn_home(), open_browser=browser)
    except LoginError as error:
        fail(str(error))
    typer.echo(f"Logged in to {provider}: {_describe(account)}.")


@auth_app.command("status")
def status() -> None:
    try:
        account = codex_account(muninn_home())
    except LoginError as error:
        fail(str(error))
    if account is None:
        typer.echo(f"codex: not logged in. Run `{LOGIN_COMMAND}`.")
        return
    typer.echo(f"codex: logged in as {_describe(account)}.")


@auth_app.command("logout")
def logout(
    provider: Annotated[Provider, typer.Argument(help="Provider to log out of.")] = Provider.CODEX,
) -> None:
    if logout_codex(muninn_home()):
        typer.echo(f"Logged out of {provider}. The saved token was deleted.")
    else:
        typer.echo(f"Not logged in to {provider}.")


def _describe(account: CodexAccount) -> str:
    return f"{account.email or 'unknown account'} (plan: {account.plan_type or 'unknown'})"
