import os
from enum import StrEnum
from typing import Annotated

import typer
from langchain_core.messages import HumanMessage

from muninn.adapters.api import API_KINDS
from muninn.adapters.api_keys import (
    KeySource,
    api_keys_path,
    find_api_key,
    remove_api_key,
    save_api_key,
)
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

auth_app = typer.Typer(
    name="auth", help="Log in to model providers or save their API keys.", no_args_is_help=True
)


CHECK_PROMPT = "Reply with OK."


class Provider(StrEnum):
    CODEX = "codex"
    ANTHROPIC = "anthropic"
    OPENAI = "openai"


@auth_app.command("login")
def login(
    provider: Annotated[Provider, typer.Argument(help="Provider to log in to.")] = Provider.CODEX,
    *,
    browser: Annotated[
        bool, typer.Option(help="Open the Codex sign-in page in a browser automatically.")
    ] = True,
) -> None:
    """Sign in to Codex, or save an Anthropic or OpenAI API key typed with hidden input."""
    if provider is not Provider.CODEX:
        _save_key(provider)
        return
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
    """Show where each API key comes from, the Codex login, then its remaining usage.

    The usage check spends one call of subscription usage. No key is ever shown.
    """
    for api_provider in (Provider.ANTHROPIC, Provider.OPENAI):
        typer.echo(_key_line(api_provider))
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
    if provider is not Provider.CODEX:
        _remove_key(provider)
    elif logout_codex(muninn_home()):
        typer.echo(f"Logged out of {provider}. The saved token was deleted.")
    else:
        typer.echo(f"Not logged in to {provider}.")


KEY_PREFIXES = {Provider.ANTHROPIC: "sk-ant-api", Provider.OPENAI: "sk-"}


def _save_key(provider: Provider) -> None:
    key = typer.prompt(
        f"{provider} API key (input is hidden)", default="", hide_input=True, show_default=False
    ).strip()
    if not key:
        fail("the key is empty; nothing was saved")
    prefix = KEY_PREFIXES[provider]
    if any(char.isspace() for char in key) or key.count(prefix) > 1:
        fail("the key looks like more than one value was pasted; nothing was saved")
    if not key.startswith(prefix) and not typer.confirm(
        f"A {provider} API key starts with {prefix}. Save this value anyway?", default=False
    ):
        fail("nothing was saved")
    try:
        save_api_key(muninn_home(), provider.value, key)
    except LoginError as error:
        fail(str(error))
    typer.echo(f"Saved the {provider} API key to {api_keys_path(muninn_home())}.")


def _remove_key(provider: Provider) -> None:
    try:
        removed = remove_api_key(muninn_home(), provider.value)
    except LoginError as error:
        fail(str(error))
    if removed:
        typer.echo(f"Logged out of {provider}. The saved key was deleted.")
    else:
        typer.echo(f"No saved key for {provider}.")


def _key_line(provider: Provider) -> str:
    variable = API_KINDS[provider.value].key_variable
    try:
        found = find_api_key(muninn_home(), provider.value, variable, os.environ)
    except LoginError as error:
        fail(str(error))
    if found is None:
        return f"{provider}: no key. Set {variable} or run `muninn auth login {provider}`."
    where = (
        f"environment variable {variable}"
        if found.source is KeySource.ENVIRONMENT
        else str(api_keys_path(muninn_home()))
    )
    return f"{provider}: key set ({where})."


def _describe(account: CodexAccount) -> str:
    return f"{account.email or 'unknown account'} (plan: {account.plan_type or 'unknown'})"


def _check_model(value: str | None) -> ModelSpec:
    try:
        return ModelSpec.parse(value or load_flow(resolve_flow("auth")).model)
    except (ValueError, FlowLoadError) as error:
        fail(str(error))
