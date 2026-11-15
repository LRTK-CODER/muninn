import contextlib
import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from muninn.core.errors import LoginError


class KeySource(StrEnum):
    ENVIRONMENT = "environment"
    FILE = "file"


@dataclass(frozen=True, slots=True)
class FoundKey:
    value: str = field(repr=False)
    source: KeySource


def api_keys_path(home: Path) -> Path:
    return home / "auth" / "api.json"


def find_api_key(
    home: Path, provider: str, variable: str, environ: Mapping[str, str]
) -> FoundKey | None:
    """Find the key of a provider: the environment variable first, then the saved file."""
    if value := environ.get(variable):
        return FoundKey(value, KeySource.ENVIRONMENT)
    if value := _read(home).get(provider):
        return FoundKey(value, KeySource.FILE)
    return None


def save_api_key(home: Path, provider: str, key: str) -> None:
    _write(home, {**_read(home), provider: key})


def remove_api_key(home: Path, provider: str) -> bool:
    keys = _read(home)
    if provider not in keys:
        return False
    del keys[provider]
    if keys:
        _write(home, keys)
    else:
        api_keys_path(home).unlink()
    return True


def _read(home: Path) -> dict[str, str]:
    path = api_keys_path(home)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as error:
        raise LoginError(f"{path} could not be read: {error.strerror}") from error
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if not isinstance(data, dict) or not all(
        isinstance(name, str) and isinstance(value, str) for name, value in data.items()
    ):
        raise LoginError(
            f"{path} is not a JSON object of provider names to key strings. Fix or delete the file."
        )
    return data


def _write(home: Path, keys: Mapping[str, str]) -> None:
    path = api_keys_path(home)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix="api.", suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(keys, handle, indent=2, sort_keys=True)
        temporary.replace(path)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise
