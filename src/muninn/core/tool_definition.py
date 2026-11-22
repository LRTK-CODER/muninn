import re
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from muninn.core.errors import FlowLoadError

BUNDLED_TOOLS = Path(__file__).resolve().parents[1] / "tools"

_TOOL_NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}")
_IMAGE = re.compile(
    r"[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?(?::[0-9]+)?"
    r"(?:/[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?)*"
    r":[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}"
    r"@sha256:[0-9a-f]{64}"
)


def _tool_name(value: str) -> str:
    if not _TOOL_NAME.fullmatch(value):
        raise ValueError(f"{value!r} must be 1-64 characters matching [a-z][a-z0-9_-]*")
    return value


def _image_with_digest(value: str) -> str:
    if not _IMAGE.fullmatch(value):
        raise ValueError(
            f"{value!r} must be a repository, a tag and a digest: "
            "repository:tag@sha256: and 64 hex characters"
        )
    return value


def _argument_list(value: list[str]) -> list[str]:
    if not value or any(not argument for argument in value):
        raise ValueError("must be a list of non-empty strings with at least one entry")
    return value


class ToolDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: Annotated[str, AfterValidator(_tool_name)]
    image: Annotated[str, AfterValidator(_image_with_digest)]
    run: Annotated[list[str], AfterValidator(_argument_list)]
    network: bool = Field(default=False, strict=True)
    output: Literal["stdout-json"] = "stdout-json"


def load_tool(
    name: str, user_dir: Path | None, bundled_dir: Path = BUNDLED_TOOLS
) -> ToolDefinition:
    """Find tool `name` in the user's tools folder, then in the tools bundled with muninn.

    A name found in both is an error, so a user file never silently replaces a bundled tool.
    """
    try:
        _tool_name(name)
    except ValueError as error:
        raise FlowLoadError(f"tool name {error}") from error
    candidates = [
        directory / f"{name}.yaml" for directory in (user_dir, bundled_dir) if directory is not None
    ]
    found = [path for path in candidates if path.is_file()]
    if not found:
        searched = ", ".join(str(path) for path in candidates)
        raise FlowLoadError(f"unknown tool {name!r}; looked for {searched}")
    if len(found) > 1:
        raise FlowLoadError(
            f"tool {name!r} is defined twice, in {found[0]} and in {found[1]}; "
            "remove one of the two files"
        )
    return _read_definition(found[0], name)


def _read_definition(path: Path, name: str) -> ToolDefinition:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise FlowLoadError(f"cannot read tool definition {path}: {error}") from error
    try:
        definition = ToolDefinition.model_validate(raw)
    except ValidationError as error:
        lines = [f"invalid tool definition {path}"]
        for item in error.errors():
            location = ".".join(str(part) for part in item["loc"]) or "(tool)"
            lines.append(f"  {location}: {item['msg']}")
        raise FlowLoadError("\n".join(lines)) from error
    if definition.name != name:
        raise FlowLoadError(
            f"invalid tool definition {path}\n  name: is {definition.name!r}, "
            f"but the file is for tool {name!r}"
        )
    return definition
