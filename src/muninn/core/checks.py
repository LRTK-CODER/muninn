import functools
import posixpath
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from muninn.core.cvss import CvssVectorError, CvssVersion, base_score
from muninn.core.models import JsonObject
from muninn.core.results import (
    EndpointAuth,
    Endpoints,
    Evidence,
    FindingReports,
    Findings,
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

_VECTORS = (("cvss_v3_1", CvssVersion.V3_1), ("cvss_v4_0", CvssVersion.V4_0))
_REPORT_TEXTS = ("cvss_reason", "impact", "reproduction", "remediation")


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


def _check_findings(
    result: Findings, earlier: Mapping[str, JsonObject], lines: SourceLines
) -> list[Issue]:
    listed = _listed_endpoints(earlier)
    issues: list[Issue] = []
    seen: dict[tuple[str, int, int], str] = {}
    for index, finding in enumerate(result.findings):
        at = f"findings[{index}]"
        issues += _line_issues(f"{at}.location", finding.location, lines)
        issues += _evidence_issues(at, finding.evidence, lines)
        endpoint = finding.endpoint
        if (
            endpoint is not None
            and listed is not None
            and _key(endpoint.method, endpoint.path) not in listed
        ):
            issues.append(
                Issue(
                    f"{at}.endpoint",
                    f"{endpoint.method} {endpoint.path} is not in the endpoint lists of the "
                    "earlier results; use a method and path from those lists, or null if the "
                    "flaw is not tied to one endpoint",
                )
            )
        spot = (posixpath.normpath(finding.location.file), finding.location.line, finding.cwe)
        if spot in seen:
            issues.append(
                Issue(
                    at,
                    f"CWE-{finding.cwe} at {finding.location.file}:{finding.location.line} "
                    f"repeats {seen[spot]}; report each flaw once",
                )
            )
        else:
            seen[spot] = at
    return issues


def _check_finding_reports(
    result: FindingReports, earlier: Mapping[str, JsonObject], lines: SourceLines
) -> list[Issue]:
    titles = _finding_titles(earlier)
    issues: list[Issue] = []
    seen: dict[int, str] = {}
    for index, report in enumerate(result.reports):
        at = f"reports[{index}]"
        if not 1 <= report.finding <= len(titles):
            issues.append(
                Issue(
                    f"{at}.finding",
                    f"{report.finding} is not the number of a finding; the findings are "
                    f"numbered 1 to {len(titles)}, and a result with no findings has no reports",
                )
            )
            continue
        if report.finding in seen:
            issues.append(
                Issue(
                    f"{at}.finding",
                    f"finding {report.finding} already has the report {seen[report.finding]}; "
                    "give one report for each finding",
                )
            )
            continue
        seen[report.finding] = at
        expected = titles[report.finding - 1]
        if report.title != expected:
            issues.append(
                Issue(
                    f"{at}.title",
                    f"the title of finding {report.finding} is {expected!r}; copy it exactly",
                )
            )
        for name, version in _VECTORS:
            try:
                base_score(version, getattr(report, name))
            except CvssVectorError as error:
                issues.append(Issue(f"{at}.{name}", str(error)))
        issues += [
            Issue(f"{at}.{name}", f"{name} is empty; write it")
            for name in _REPORT_TEXTS
            if not getattr(report, name).strip()
        ]
    left_out = [str(number) for number in range(1, len(titles) + 1) if number not in seen]
    if left_out:
        issues.append(
            Issue(
                "reports",
                f"findings {', '.join(left_out)} have no report; give one report for each finding",
            )
        )
    return issues


def _finding_titles(earlier: Mapping[str, JsonObject]) -> list[str]:
    saved = [s for s in earlier.values() if s.get("schema") == Findings.schema_id()]
    return [finding.title for finding in Findings.from_json(saved[-1]).findings] if saved else []


def _listed_endpoints(earlier: Mapping[str, JsonObject]) -> set[tuple[str, str]] | None:
    """Every endpoint the earlier results list, or None when no earlier result lists any."""
    lists = [
        [(e.method, e.path) for e in Endpoints.from_json(saved).endpoints]
        if saved.get("schema") == Endpoints.schema_id()
        else [(e.method, e.path) for e in EndpointAuth.from_json(saved).endpoints]
        for saved in earlier.values()
        if saved.get("schema") in (Endpoints.schema_id(), EndpointAuth.schema_id())
    ]
    if not lists:
        return None
    return {_key(method, path) for listed in lists for method, path in listed}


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
    return [
        issue
        for number, cited in enumerate(evidence)
        for issue in _line_issues(f"{at}.evidence[{number}]", cited, lines)
    ]


def _line_issues(where: str, cited: Evidence, lines: SourceLines) -> list[Issue]:
    count = lines(cited.file)
    if count is None:
        return [Issue(where, f"{cited.file!r} is not a text file in the project source")]
    if cited.line > count:
        return [
            Issue(
                where,
                f"line {cited.line} is past the end of {cited.file}, which has {count} lines",
            )
        ]
    return []


RESULT_CHECKS: Mapping[str, Check] = {
    Endpoints.schema_id(): _check_endpoints,
    EndpointAuth.schema_id(): _check_endpoint_auth,
    Findings.schema_id(): _check_findings,
    FindingReports.schema_id(): _check_finding_reports,
}
