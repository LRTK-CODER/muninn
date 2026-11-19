from typing import Literal

from muninn.core.results import endpoint_key

type Access = Literal["public", "authenticated", "unknown"]
type EndpointKey = tuple[str, str]


def normalize_endpoint(method: str, path: str) -> EndpointKey:
    return endpoint_key(method, path)
