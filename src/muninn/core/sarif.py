import posixpath
from dataclasses import dataclass
from urllib.parse import quote

from muninn.core.cvss import CvssScore, CvssVectorError, CvssVersion, Rating, base_score
from muninn.core.models import JsonObject
from muninn.core.results import Evidence, Finding, FindingReport, FindingReports, Findings

SARIF_SCHEMA_URL = "https://json.schemastore.org/sarif-2.1.0.json"

RATING_ORDER: tuple[Rating, ...] = ("none", "low", "medium", "high", "critical")
LEVELS: dict[Rating, str] = {
    "none": "note",
    "low": "note",
    "medium": "warning",
    "high": "error",
    "critical": "error",
}
UNRATED_LEVEL = "warning"


@dataclass(frozen=True, slots=True)
class _ScoredReport:
    report: FindingReport
    v3_1: CvssScore
    v4_0: CvssScore


def sarif_log(findings: Findings, reports: FindingReports | None, tool_version: str) -> JsonObject:
    kinds: dict[str, set[int]] = {}
    for finding in findings.findings:
        kinds.setdefault(finding.kind, set()).add(finding.cwe)
    rule_index = {kind: index for index, kind in enumerate(kinds)}
    results = [
        _result(finding, rule_index[finding.kind], _scored_report(number, finding, reports))
        for number, finding in enumerate(findings.findings, 1)
    ]
    rules = [{"id": kind, "properties": {"cwe": sorted(cwes)}} for kind, cwes in kinds.items()]
    return {
        "$schema": SARIF_SCHEMA_URL,
        "version": "2.1.0",
        "runs": [
            {
                "tool": {"driver": {"name": "muninn", "version": tool_version, "rules": rules}},
                "results": results,
            }
        ],
    }


def _result(finding: Finding, rule_index: int, scored: _ScoredReport | None) -> JsonObject:
    properties: JsonObject = {
        "cwe": finding.cwe,
        "list": "hardening" if finding.is_hardening else "findings",
        "endpoint": None
        if finding.endpoint is None
        else {"method": finding.endpoint.method, "path": finding.endpoint.path},
    }
    level = UNRATED_LEVEL
    if scored is not None:
        level = LEVELS[max(scored.v3_1.rating, scored.v4_0.rating, key=RATING_ORDER.index)]
        report = scored.report
        properties |= {
            "cvss_v3_1": _cvss(report.cvss_v3_1, scored.v3_1),
            "cvss_v4_0": _cvss(report.cvss_v4_0, scored.v4_0),
            "cvss_reason": report.cvss_reason,
            "impact": report.impact,
            "reproduction": report.reproduction,
            "remediation": report.remediation,
        }
    return {
        "ruleId": finding.kind,
        "ruleIndex": rule_index,
        "level": level,
        "message": {"text": f"{finding.title}\n\n{finding.reason}"},
        "locations": [_location(finding.location)],
        "relatedLocations": [_location(place) for place in _distinct(finding.evidence)],
        "properties": properties,
    }


def _cvss(vector: str, scored: CvssScore) -> JsonObject:
    return {"vector": vector, "score": scored.score, "rating": scored.rating}


def _scored_report(
    number: int, finding: Finding, reports: FindingReports | None
) -> _ScoredReport | None:
    for report in () if reports is None else reports.reports:
        if report.finding != number or report.title != finding.title:
            continue
        try:
            v3_1 = base_score(CvssVersion.V3_1, report.cvss_v3_1)
            v4_0 = base_score(CvssVersion.V4_0, report.cvss_v4_0)
        except CvssVectorError:
            continue
        return _ScoredReport(report, v3_1, v4_0)
    return None


def _distinct(places: list[Evidence]) -> list[Evidence]:
    seen: dict[tuple[str, int], Evidence] = {}
    for place in places:
        seen.setdefault((posixpath.normpath(place.file), place.line), place)
    return list(seen.values())


def _location(place: Evidence) -> JsonObject:
    uri = quote(posixpath.normpath(place.file))
    return {
        "physicalLocation": {
            "artifactLocation": {"uri": uri, "uriBaseId": "SRCROOT"},
            "region": {"startLine": place.line},
        }
    }
