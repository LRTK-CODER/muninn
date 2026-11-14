import re
from typing import Literal

type Access = Literal["public", "authenticated", "unknown"]
type EndpointKey = tuple[str, str]

_PARAMETER_SEGMENT = re.compile(r"\{[^{}]*\}|<[^<>]*>|:[A-Za-z_][\w-]*")
_SLASHES = re.compile(r"/{2,}")


def normalize_endpoint(method: str, path: str) -> EndpointKey:
    return method.strip().upper(), normalize_path(path)


def normalize_path(path: str) -> str:
    bare = path.strip().split("?", 1)[0].split("#", 1)[0]
    segments = [
        "{}" if _PARAMETER_SEGMENT.fullmatch(segment) else segment
        for segment in _SLASHES.sub("/", "/" + bare).split("/")
    ]
    joined = "/".join(segments)
    return joined.rstrip("/") or "/"
