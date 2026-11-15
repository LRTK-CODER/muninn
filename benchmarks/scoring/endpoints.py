from typing import Literal

from muninn.core.results import normalize_path

type Access = Literal["public", "authenticated", "unknown"]
type EndpointKey = tuple[str, str]


def normalize_endpoint(method: str, path: str) -> EndpointKey:
    return method.strip().upper(), normalize_path(path)
