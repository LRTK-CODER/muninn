import functools
import posixpath
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple

from muninn.core.cvss import CvssVectorError, CvssVersion, base_score
from muninn.core.models import JsonObject
from muninn.core.named_endpoints import named_endpoints
from muninn.core.results import (
    PLACEHOLDER,
    ControlledEndpoint,
    ControlVerdict,
    EndpointAuth,
    EndpointControls,
    Endpoints,
    Evidence,
    FindingReports,
    Findings,
    ListedEndpoint,
    NodeResult,
    earlier_listed,
    endpoint_key,
    listed_name,
)
from muninn.core.results import (
    Issue as Issue,
)

type SourceLines = Callable[[str], int | None]
type Check = Callable[[Any, Mapping[str, JsonObject], SourceLines], list[Issue]]
type _Seen = dict[tuple[str, str], str]

HTTP_METHODS = frozenset(
    {"GET", "HEAD", "POST", "PUT", "DELETE", "CONNECT", "OPTIONS", "TRACE", "PATCH"}
)

_LITERAL = re.compile(r"/[^{}<>?#\s]*")
_EXPRESS_PARAMETER = re.compile(r"(?:^|/):[A-Za-z_]")

SHORT_LIST_MIN_NAMED = 10
SHORT_LIST_SHARE = 0.8
SHORT_LIST_SHOWN = 10

_VECTORS = (("cvss_v3_1", CvssVersion.V3_1), ("cvss_v4_0", CvssVersion.V4_0))
_REPORT_TEXTS = ("cvss_reason", "impact", "reproduction", "remediation")


def check_result(
    result: NodeResult,
    earlier: Mapping[str, JsonObject],
    lines: SourceLines,
    said: str | None = None,
) -> list[Issue]:
    """Check what the result schema cannot: rules across fields, notation, and evidence.

    `lines` gives the line count of a text file in the project source, or None. `said` is the
    last message the node wrote before it gave the structured answer, or None when there is none.
    """
    check = RESULT_CHECKS.get(result.schema_id())
    if check is None:
        return []
    issues = check(result, earlier, functools.cache(lines))
    if isinstance(result, Endpoints) and said is not None:
        issues += _short_list_issues(result, said)
    return issues


def _short_list_issues(result: Endpoints, said: str) -> list[Issue]:
    named = named_endpoints(said)
    listed = {endpoint_key(entry.method, entry.path) for entry in result.endpoints}
    missing = [(method, path) for method, path in named if endpoint_key(method, path) not in listed]
    present = len(named) - len(missing)
    if not listed or len(named) < SHORT_LIST_MIN_NAMED or present >= SHORT_LIST_SHARE * len(named):
        return []
    shown = ", ".join(f"{method} {path}" for method, path in missing[:SHORT_LIST_SHOWN])
    more = len(missing) - SHORT_LIST_SHOWN
    return [
        Issue(
            "endpoints",
            f"the message you wrote before this answer names {len(named)} endpoints, each with a "
            f"method and a path, and {len(missing)} of them are missing from this result: {shown}"
            f"{f' and {more} more' if more > 0 else ''}. Write every endpoint the service serves "
            "into this structured answer itself, in full, because a list in an earlier message "
            "does not count. Leave out an endpoint that you named only to rule it out.",
        )
    ]


def _check_endpoints(
    result: Endpoints, earlier: Mapping[str, JsonObject], lines: SourceLines
) -> list[Issue]:
    issues: list[Issue] = []
    if not result.endpoints:
        issues.append(
            Issue(
                "endpoints",
                "the result lists no endpoint; write every HTTP endpoint the service serves into "
                "this structured answer itself, in full, because a list in an earlier message "
                "does not count; if the service serves no HTTP endpoint, give the empty list again",
            )
        )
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
            if endpoint_key(listed.method, listed.path) not in seen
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


class _KindRule(NamedTuple):
    kinds: frozenset[str]
    controls: tuple[str, ...]
    needs_request_body: bool = False


_KIND_RULES = (
    _KindRule(
        frozenset({"login", "registration", "credential_reset"}), ("attempts", "enumeration")
    ),
    _KindRule(frozenset({"upload"}), ("file",)),
    _KindRule(frozenset({"payment", "state_change"}), ("workflow",)),
    _KindRule(frozenset({"create", "update"}), ("fields",), needs_request_body=True),
)


def _check_endpoint_controls(
    result: EndpointControls, earlier: Mapping[str, JsonObject], lines: SourceLines
) -> list[Issue]:
    listed = earlier_listed(earlier)
    issues: list[Issue] = []
    seen: _Seen = {}
    for index, endpoint in enumerate(result.endpoints):
        at = f"endpoints[{index}]"
        label = f"{endpoint.method} {endpoint.path}"
        issues += _repeated(at, endpoint.method, endpoint.path, seen)
        source = (
            None if listed is None else listed.get(endpoint_key(endpoint.method, endpoint.path))
        )
        if listed is not None and source is None:
            issues.append(
                Issue(
                    at,
                    f"{label} is not in the endpoints result; use a method and path from that list",
                )
            )
        if source is not None and label != listed_name(source):
            issues.append(
                Issue(
                    at,
                    f"{label!r} is written differently from the endpoints result; "
                    f"write it as the listed {listed_name(source)}",
                )
            )
        if not endpoint.kinds:
            issues.append(Issue(f"{at}.kinds", f"{label}: give at least one kind"))
        must = _must_judge(endpoint, source)
        for name, cell in endpoint.controls.cells():
            issues += _cell_issues(
                f"{at}.controls.{name}", f"{label}, {name}", cell, lines, must_judge=name in must
            )
    if listed is not None:
        left_out = [
            listed_name(listed_endpoint)
            for key, listed_endpoint in listed.items()
            if key not in seen
        ]
        if left_out:
            issues.append(
                Issue(
                    "endpoints",
                    f"the endpoints result lists {', '.join(left_out)}, which this result "
                    "leaves out; give an entry for every listed endpoint",
                )
            )
    return issues


def _cell_issues(
    where: str, prefix: str, cell: ControlVerdict, lines: SourceLines, *, must_judge: bool
) -> list[Issue]:
    issues: list[Issue] = []
    if cell.verdict == "not_applicable":
        if cell.evidence:
            issues.append(Issue(where, f"{prefix}: not_applicable takes no evidence"))
        if must_judge:
            issues.append(
                Issue(
                    where,
                    f"{prefix}: this kind of endpoint must be judged for this control; "
                    "give present or missing",
                )
            )
    elif not cell.evidence:
        issues.append(Issue(where, f"{prefix}: {cell.verdict} needs an evidence line"))
    return issues + [
        Issue(issue.where, f"{prefix}: {issue.message}")
        for issue in _evidence_issues(where, cell.evidence, lines)
    ]


def _must_judge(endpoint: ControlledEndpoint, source: ListedEndpoint | None) -> set[str]:
    has_body = source is not None and source.request_body is not None
    return {
        control
        for rule in _KIND_RULES
        if rule.kinds & set(endpoint.kinds) and (has_body or not rule.needs_request_body)
        for control in rule.controls
    }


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
            and endpoint_key(endpoint.method, endpoint.path) not in listed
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
    return {endpoint_key(method, path) for listed in lists for method, path in listed}


def _repeated(at: str, method: str, path: str, seen: _Seen) -> list[Issue]:
    key = endpoint_key(method, path)
    if key in seen:
        return [Issue(at, f"{method} {path} repeats {seen[key]}; list each method and path once")]
    seen[key] = at
    return []


def _is_openapi_path(path: str) -> bool:
    return (
        path.startswith("/")
        and _EXPRESS_PARAMETER.search(path) is None
        and _LITERAL.fullmatch(PLACEHOLDER.sub("", path)) is not None
    )


def _path_parameter_issues(at: str, endpoint: ListedEndpoint) -> list[Issue]:
    placeholders = PLACEHOLDER.findall(endpoint.path)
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


def is_in_source(cited: Evidence, lines: SourceLines) -> bool:
    return not _line_issues("", cited, lines)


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
    EndpointControls.schema_id(): _check_endpoint_controls,
    Findings.schema_id(): _check_findings,
    FindingReports.schema_id(): _check_finding_reports,
}
