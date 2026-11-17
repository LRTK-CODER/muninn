import json
from typing import Any

import pytest
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import ValidationError

from muninn.core.results import RESULT_SCHEMAS, Endpoints, FindingReports, Findings

PLACE = {"file": "app/users.py", "line": 12}

ENDPOINT: dict[str, Any] = {
    "method": "POST",
    "path": "/users/{id}/orders",
    "summary": "Creates an order for a user.",
    "evidence": [PLACE],
    "parameters": [
        {
            "name": "id",
            "in": "path",
            "type": "integer",
            "required": True,
            "description": "The user who places the order.",
            "evidence": [PLACE],
        },
        {
            "name": "X-Trace",
            "in": "header",
            "type": "unknown",
            "required": False,
            "description": "Read but never used.",
            "evidence": [PLACE],
        },
    ],
    "request_body": {
        "media_type": "application/json",
        "fields": [
            {
                "name": "address.city",
                "type": "string",
                "required": True,
                "description": "Delivery city.",
                "evidence": [PLACE],
            }
        ],
    },
}


def endpoints(**changes: Any) -> dict[str, Any]:
    return {"schema": "endpoints/2", "endpoints": [{**ENDPOINT, **changes}]}


def test_a_full_endpoint_round_trips_with_the_in_key() -> None:
    result = Endpoints.from_json(endpoints())

    assert result.to_json() == endpoints()
    [endpoint] = result.endpoints
    assert endpoint.parameters[0].location == "path"


def test_an_endpoint_without_a_body_has_a_null_request_body() -> None:
    result = Endpoints.from_json(endpoints(request_body=None, parameters=[]))

    assert result.endpoints[0].request_body is None
    assert result.to_json()["endpoints"][0]["request_body"] is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("parameters", [{**ENDPOINT["parameters"][0], "in": "body"}]),
        ("parameters", [{**ENDPOINT["parameters"][0], "type": "float"}]),
        ("parameters", [{**ENDPOINT["parameters"][0], "extra": 1}]),
        ("parameters", [{**ENDPOINT["parameters"][0], "location": "path"}]),
        ("request_body", {**ENDPOINT["request_body"], "media_type": None}),
        ("request_body", {"media_type": "application/json", "fields": [{"name": "a"}]}),
        ("summary", None),
        ("extra", 1),
    ],
)
def test_bad_endpoints_are_rejected(field: str, value: Any) -> None:
    with pytest.raises(ValidationError):
        Endpoints.from_json(endpoints(**{field: value}))


def test_the_version_one_result_is_stale_not_a_crash() -> None:
    old = {
        "schema": "endpoints/1",
        "endpoints": [{"method": "GET", "path": "/users", "evidence": [PLACE]}],
    }

    with pytest.raises(ValueError, match="expected schema 'endpoints/2'"):
        Endpoints.from_json(old)


def walk(node: Any, defs: dict[str, Any]) -> list[dict[str, Any]]:
    """Return every object schema reachable from node, following $ref."""
    if isinstance(node, list):
        return [found for item in node for found in walk(item, defs)]
    if not isinstance(node, dict):
        return []
    if "$ref" in node:
        return walk(defs[node["$ref"].removeprefix("#/$defs/")], defs)
    found = [node] if node.get("type") == "object" or "properties" in node else []
    for key, value in node.items():
        if key != "$defs":
            found += walk(value, defs)
    return found


def test_the_json_schema_is_strict_and_flat() -> None:
    schema = Endpoints.model_json_schema()
    objects = walk(schema, schema["$defs"])

    assert len(objects) >= 5
    for obj in objects:
        assert "properties" in obj, "free-form object"
        assert obj["additionalProperties"] is False
        assert set(obj["required"]) == set(obj["properties"])


def test_the_json_schema_has_no_recursive_reference() -> None:
    schema = Endpoints.model_json_schema()

    def refs(name: str, path: tuple[str, ...]) -> None:
        assert name not in path, f"recursive reference to {name}"
        text = str(schema["$defs"][name])
        for other in schema["$defs"]:
            if f"#/$defs/{other}'" in text:
                refs(other, (*path, name))

    for name in schema["$defs"]:
        refs(name, ())


def test_the_model_sees_in_not_location() -> None:
    parameter = Endpoints.model_json_schema()["$defs"]["Parameter"]

    assert "in" in parameter["properties"]
    assert "location" not in parameter["properties"]
    assert parameter["properties"]["in"]["enum"] == ["path", "query", "header", "cookie"]


def test_the_data_types_are_closed() -> None:
    schema = Endpoints.model_json_schema()

    assert schema["$defs"]["Parameter"]["properties"]["type"]["enum"] == [
        "string",
        "integer",
        "number",
        "boolean",
        "array",
        "object",
        "file",
        "unknown",
    ]


def test_the_registry_serves_version_two_under_the_flow_name() -> None:
    assert RESULT_SCHEMAS["endpoints"] is Endpoints
    assert Endpoints.schema_id() == "endpoints/2"


def test_the_strict_function_schema_a_provider_receives_is_inlined_and_closed() -> None:
    tool = convert_to_openai_tool(Endpoints, strict=True)
    parameters = tool["function"]["parameters"]

    assert "$defs" not in parameters
    assert '"$ref"' not in json.dumps(parameters)
    objects = walk(parameters, {})
    assert len(objects) >= 5
    for obj in objects:
        assert obj["additionalProperties"] is False
        assert set(obj["required"]) == set(obj["properties"])
    endpoint = parameters["properties"]["endpoints"]["items"]
    assert set(endpoint["properties"]) == {
        "method",
        "path",
        "summary",
        "evidence",
        "parameters",
        "request_body",
    }
    assert "in" in endpoint["properties"]["parameters"]["items"]["properties"]


def test_findings_round_trip_and_are_registered() -> None:
    data: dict[str, Any] = {
        "schema": "findings/1",
        "findings": [
            {
                "title": "SQL injection in order search",
                "kind": "sql_injection",
                "cwe": 89,
                "location": PLACE,
                "endpoint": {"method": "GET", "path": "/orders/search"},
                "reason": "q is joined into the query.",
                "evidence": [PLACE],
            },
            {
                "title": "Hard-coded key",
                "kind": "hardcoded_secret",
                "cwe": 798,
                "location": PLACE,
                "endpoint": None,
                "reason": "The key is in the source.",
                "evidence": [],
            },
        ],
    }

    assert Findings.from_json(data).to_json() == data
    assert RESULT_SCHEMAS["findings"] is Findings
    assert Findings.schema_id() == "findings/1"


@pytest.mark.parametrize(
    ("field", "value"),
    [("cwe", 0), ("endpoint", {"method": "GET"}), ("severity", "high")],
)
def test_bad_findings_are_rejected(field: str, value: Any) -> None:
    finding: dict[str, Any] = {
        "title": "t",
        "kind": "k",
        "cwe": 89,
        "location": PLACE,
        "endpoint": None,
        "reason": "r",
        "evidence": [],
    }

    with pytest.raises(ValidationError):
        Findings.from_json({"schema": "findings/1", "findings": [{**finding, field: value}]})


def test_the_strict_function_schema_of_findings_is_inlined_and_closed() -> None:
    parameters = convert_to_openai_tool(Findings, strict=True)["function"]["parameters"]

    assert '"$ref"' not in json.dumps(parameters)
    objects = walk(parameters, {})
    assert len(objects) >= 4
    for obj in objects:
        assert obj["additionalProperties"] is False
        assert set(obj["required"]) == set(obj["properties"])


REPORT: dict[str, Any] = {
    "finding": 1,
    "title": "SQL injection in order search",
    "cvss_v3_1": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H",
    "cvss_v4_0": "CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N",
    "cvss_reason": "No login is needed.",
    "impact": "An attacker reads every order.",
    "reproduction": "GET /orders/search?q=' OR 1=1--",
    "remediation": "Bind q as a parameter in orders.py.",
}


def test_finding_reports_round_trip_and_are_registered() -> None:
    data: dict[str, Any] = {"schema": "finding-reports/1", "reports": [REPORT]}

    assert FindingReports.from_json(data).to_json() == data
    assert RESULT_SCHEMAS["finding-reports"] is FindingReports
    assert FindingReports.schema_id() == "finding-reports/1"


@pytest.mark.parametrize(
    ("field", "value"),
    [("finding", 0), ("severity", "high"), ("impact", None)],
)
def test_bad_finding_reports_are_rejected(field: str, value: Any) -> None:
    with pytest.raises(ValidationError):
        FindingReports.from_json(
            {"schema": "finding-reports/1", "reports": [{**REPORT, field: value}]}
        )


def test_the_strict_function_schema_of_finding_reports_is_inlined_and_closed() -> None:
    parameters = convert_to_openai_tool(FindingReports, strict=True)["function"]["parameters"]

    assert '"$ref"' not in json.dumps(parameters)
    objects = walk(parameters, {})
    assert len(objects) >= 2
    for obj in objects:
        assert obj["additionalProperties"] is False
        assert set(obj["required"]) == set(obj["properties"])
    assert set(parameters["properties"]["reports"]["items"]["properties"]) == set(REPORT)
