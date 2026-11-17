import posixpath
from urllib.parse import quote

from muninn.core.models import JsonObject
from muninn.core.results import Evidence, Findings

SARIF_SCHEMA_URL = "https://json.schemastore.org/sarif-2.1.0.json"


def sarif_log(findings: Findings, tool_version: str) -> JsonObject:
    kinds: dict[str, set[int]] = {}
    for finding in findings.findings:
        kinds.setdefault(finding.kind, set()).add(finding.cwe)
    rule_index = {kind: index for index, kind in enumerate(kinds)}
    results = [
        {
            "ruleId": finding.kind,
            "ruleIndex": rule_index[finding.kind],
            "level": "warning",
            "message": {"text": f"{finding.title}\n\n{finding.reason}"},
            "locations": [_location(finding.location)],
            "relatedLocations": [_location(place) for place in _distinct(finding.evidence)],
            "properties": {
                "cwe": finding.cwe,
                "endpoint": None
                if finding.endpoint is None
                else {"method": finding.endpoint.method, "path": finding.endpoint.path},
            },
        }
        for finding in findings.findings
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
