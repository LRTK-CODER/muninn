import json
import os
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

MUNINN_VARIABLE = "DEVGATES_MUNINN"
UV_VARIABLE = "DEVGATES_UV"
FIVE_HOUR_USAGE = re.compile(r"\b5h\s+(\d+)%")
WEEK_USAGE = re.compile(r"\b7d\s+(\d+)%")


class MuninnError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class SpendStatus:
    """What `muninn spend status --json` says. A cap of None means the provider has no cap."""

    caps: Mapping[str, float | None]
    runs: Mapping[str, float]


@dataclass(frozen=True, slots=True)
class CodexUsage:
    """The usage of the Codex login in percent. A window that the status line does not show is
    None."""

    five_hour: int | None
    week: int | None


def uv_program() -> str:
    return os.environ.get(UV_VARIABLE, "uv")


def muninn_command() -> list[str]:
    """The program that runs muninn. A test names a fake in DEVGATES_MUNINN."""
    named = os.environ.get(MUNINN_VARIABLE)
    return [named] if named else [uv_program(), "run", "muninn"]


def run_muninn(arguments: Sequence[str], checkout: Path) -> str:
    result = subprocess.run(
        [*muninn_command(), *arguments], cwd=checkout, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        said = result.stderr.strip() or f"exit code {result.returncode}"
        raise MuninnError(f"muninn {' '.join(arguments)} in {checkout}: {said}")
    return result.stdout


def parse_spend_status(text: str) -> SpendStatus:
    try:
        data = json.loads(text)
        providers = data["providers"]
        caps = {
            name: None if entry["cap_usd"] is None else float(entry["cap_usd"])
            for name, entry in providers.items()
        }
        runs = {run: float(usd) for run, usd in data.get("runs", {}).items()}
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise MuninnError(
            f"muninn spend status --json printed something unexpected: {error}"
        ) from error
    return SpendStatus(caps, runs)


def spend_status(checkout: Path, run_ids: Sequence[str] = ()) -> SpendStatus:
    arguments = ["spend", "status", "--json"]
    for run_id in run_ids:
        arguments += ["--run", run_id]
    return parse_spend_status(run_muninn(arguments, checkout))


def codex_usage(text: str) -> CodexUsage:
    five = FIVE_HOUR_USAGE.search(text)
    week = WEEK_USAGE.search(text)
    return CodexUsage(
        five_hour=int(five.group(1)) if five else None,
        week=int(week.group(1)) if week else None,
    )


def codex_usage_now(checkout: Path) -> CodexUsage:
    return codex_usage(run_muninn(["auth", "status"], checkout))
