from enum import StrEnum
from typing import Annotated

import typer
from langchain_core.messages import HumanMessage

from muninn.adapters.codex import (
    CALLBACK_PORT,
    LOGIN_COMMAND,
    CodexAccount,
    codex_account,
    login_codex,
    logout_codex,
)
from muninn.adapters.paths import muninn_home
from muninn.cli.common import fail, format_usage, model_provider
from muninn.core.errors import (
    FlowLoadError,
    LoginError,
    ModelCallError,
    ModelUnavailableError,
    UsageLimitError,
)
from muninn.core.flow import ModelSpec, load_flow, resolve_flow

auth_app = typer.Typer(name="auth", help="Log in to model providers.", no_args_is_help=True)


CHECK_PROMPT = "Reply with OK."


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
def status(
    ctx: typer.Context,
    model: Annotated[
        str | None,
        typer.Option(
            help="Model for the usage check, as codex:<name>. Default: the auth flow's model."
        ),
    ] = None,
) -> None:
    """Show the login, then one short model call to read the remaining subscription usage.

    The check spends one call of subscription usage.
    """
    try:
        account = codex_account(muninn_home())
    except LoginError as error:
        fail(str(error))
    if account is None:
        typer.echo(f"codex: not logged in. Run `{LOGIN_COMMAND}`.")
        return
    typer.echo(f"codex: logged in as {_describe(account)}.")
    spec = _check_model(model)
    try:
        chat = model_provider(ctx).chat_model(spec)
    except ModelUnavailableError as error:
        fail(str(error))
    failure: str | None = None
    try:
        chat.model.invoke([HumanMessage(CHECK_PROMPT)])
    except UsageLimitError as error:
        typer.echo(f"codex: {error}")
    except ModelCallError as error:
        failure = str(error)
    typer.echo(f"codex usage: {format_usage(chat.usage()) or 'not reported'}")
    if failure:
        fail(failure)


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


def _check_model(value: str | None) -> ModelSpec:
    try:
        return ModelSpec.parse(value or load_flow(resolve_flow("auth")).model)
    except (ValueError, FlowLoadError) as error:
        fail(str(error))
