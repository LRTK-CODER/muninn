import functools
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from muninn.core.models import JsonObject
from muninn.core.results import (
    EndpointAuth,
    Endpoints,
    Evidence,
    ListedEndpoint,
    NodeResult,
    normalize_path,
)

type SourceLines = Callable[[str], int | None]
type Check = Callable[[Any, Mapping[str, JsonObject], SourceLines], list[Issue]]
type _Seen = dict[tuple[str, str], str]

HTTP_METHODS = frozenset(
    {"GET", "HEAD", "POST", "PUT", "DELETE", "CONNECT", "OPTIONS", "TRACE", "PATCH"}
)

_PLACEHOLDER = re.compile(r"\{([A-Za-z_][\w.-]*)\}")
_LITERAL = re.compile(r"/[^{}<>?#\s]*")
_EXPRESS_PARAMETER = re.compile(r"(?:^|/):[A-Za-z_]")


@dataclass(frozen=True, slots=True)
class Issue:
    """A rule the result breaks. `where` points into the result, as `endpoints[1].path`."""

    where: str
    message: str

    def to_json(self) -> JsonObject:
        return {"where": self.where, "message": self.message}


def check_result(
    result: NodeResult, earlier: Mapping[str, JsonObject], lines: SourceLines
) -> list[Issue]:
    """Check what the result schema cannot: rules across fields, notation, and evidence.

    `lines` gives the line count of a text file in the project source, or None.
    """
    check = RESULT_CHECKS.get(result.schema_id())
    return [] if check is None else check(result, earlier, functools.cache(lines))


def _check_endpoints(
    result: Endpoints, earlier: Mapping[str, JsonObject], lines: SourceLines
) -> list[Issue]:
    issues: list[Issue] = []
    seen: _Seen = {}
    for index, endpoint in enumerate(result.endpoints):
        at = f"endpoints[{index}]"
        if endpoint.method not in HTTP_METHODS:
            issues.append(
                Issue(
                    f"{at}.method",
                    f"{endpoint.method!r} is not one upper-case HTTP method; "
                    "give one entry per method",
                )
            )
        issues += _repeated(at, endpoint.method, endpoint.path, seen)
        if _is_openapi_path(endpoint.path):
            issues += _path_parameter_issues(at, endpoint)
        else:
            issues.append(
                Issue(
                    f"{at}.path",
                    f"{endpoint.path!r} is not an OpenAPI path; start it with a slash, write each "
                    "path parameter as {name}, and leave out the query string",
                )
            )
        issues += _evidence_issues(at, endpoint.evidence, lines)
        for number, parameter in enumerate(endpoint.parameters):
            issues += _evidence_issues(f"{at}.parameters[{number}]", parameter.evidence, lines)
        fields = endpoint.request_body.fields if endpoint.request_body else []
        for number, field in enumerate(fields):
            issues += _evidence_issues(f"{at}.request_body.fields[{number}]", field.evidence, lines)
    return issues


def _check_endpoint_auth(
    result: EndpointAuth, earlier: Mapping[str, JsonObject], lines: SourceLines
) -> list[Issue]:
    issues: list[Issue] = []
    seen: _Seen = {}
    for index, endpoint in enumerate(result.endpoints):
        at = f"endpoints[{index}]"
        issues += _repeated(at, endpoint.method, endpoint.path, seen)
        issues += _evidence_issues(at, endpoint.evidence, lines)
    for node_id, saved in earlier.items():
        if saved.get("schema") != Endpoints.schema_id():
            continue
        left_out = [
            f"{listed.method} {listed.path}"
            for listed in Endpoints.from_json(saved).endpoints
            if _key(listed.method, listed.path) not in seen
        ]
        if left_out:
            issues.append(
                Issue(
                    "endpoints",
                    f"the {node_id} result lists {', '.join(left_out)}, which this result "
                    "leaves out; give an entry for every listed endpoint",
                )
            )
    return issues


def _key(method: str, path: str) -> tuple[str, str]:
    return method.strip().upper(), _PLACEHOLDER.sub("{}", normalize_path(path))


def _repeated(at: str, method: str, path: str, seen: _Seen) -> list[Issue]:
    key = _key(method, path)
    if key in seen:
        return [Issue(at, f"{method} {path} repeats {seen[key]}; list each method and path once")]
    seen[key] = at
    return []


def _is_openapi_path(path: str) -> bool:
    return (
        path.startswith("/")
        and _EXPRESS_PARAMETER.search(path) is None
        and _LITERAL.fullmatch(_PLACEHOLDER.sub("", path)) is not None
    )


def _path_parameter_issues(at: str, endpoint: ListedEndpoint) -> list[Issue]:
    placeholders = _PLACEHOLDER.findall(endpoint.path)
    in_path = {
        parameter.name: number
        for number, parameter in enumerate(endpoint.parameters)
        if parameter.location == "path"
    }
    issues: list[Issue] = []
    missing = [name for name in placeholders if name not in in_path]
    if missing:
        issues.append(
            Issue(
                f"{at}.parameters",
                f"the path has {', '.join('{' + name + '}' for name in missing)} but no "
                "parameter with in: path and that name; add one for each",
            )
        )
    for name, number in in_path.items():
        if name not in placeholders:
            issues.append(
                Issue(
                    f"{at}.parameters[{number}]",
                    f"{name!r} has in: path, but the path has no {{{name}}}; "
                    "fix the path or the parameter",
                )
            )
    return issues


def _evidence_issues(at: str, evidence: Sequence[Evidence], lines: SourceLines) -> list[Issue]:
    issues: list[Issue] = []
    for number, cited in enumerate(evidence):
        where = f"{at}.evidence[{number}]"
        count = lines(cited.file)
        if count is None:
            issues.append(Issue(where, f"{cited.file!r} is not a text file in the project source"))
        elif cited.line > count:
            issues.append(
                Issue(
                    where,
                    f"line {cited.line} is past the end of {cited.file}, which has {count} lines",
                )
            )
    return issues


RESULT_CHECKS: Mapping[str, Check] = {
    Endpoints.schema_id(): _check_endpoints,
    EndpointAuth.schema_id(): _check_endpoint_auth,
}
