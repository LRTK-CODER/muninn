import json
from typing import Any, ClassVar

import pytest
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import ValidationError

from benchmarks.scoring.vulnerabilities import normalize_file
from muninn.core.checks import Issue, check_result
from muninn.core.results import (
    CONTROL_CWES,
    CONTROL_NAMES,
    HARDENING_CWES,
    RESULT_SCHEMAS,
    AnswerControls,
    Controls,
    EndpointAuth,
    EndpointControls,
    EndpointControlsAnswer,
    Endpoints,
    Evidence,
    Finding,
    FindingReports,
    Findings,
    InSource,
    NodeResult,
    Report,
    earlier_listed,
    endpoint_key,
    normalized_file,
)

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


def test_a_result_counts_the_entries_of_all_its_lists() -> None:
    assert Endpoints.model_validate({"endpoints": [ENDPOINT, ENDPOINT]}).entry_count() == 2
    assert Report(text="done").entry_count() == 0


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


def test_the_hardening_list_of_a_finding_is_computed_and_never_stored() -> None:
    plain: dict[str, Any] = {
        "schema": "findings/1",
        "findings": [
            {
                "title": "Hard-coded key",
                "kind": "hardcoded_secret",
                "cwe": 798,
                "location": PLACE,
                "endpoint": None,
                "reason": "The key is in the source.",
                "evidence": [],
            }
        ],
    }

    loaded = Findings.from_json(plain)

    assert loaded.findings[0].is_hardening
    assert loaded.to_json() == plain
    assert "is_hardening" not in loaded.findings[0].model_dump()
    properties = convert_to_openai_tool(Findings, strict=True)["function"]["parameters"]
    assert set(properties["properties"]["findings"]["items"]["properties"]) == {
        "title",
        "kind",
        "cwe",
        "location",
        "endpoint",
        "reason",
        "evidence",
    }


def test_the_hardening_table_holds_the_cwes_the_owner_chose() -> None:
    assert sorted(HARDENING_CWES) == [
        204, 209, 215, 307, 312, 321, 328, 330, 400, 532, 613, 614, 770, 798, 916, 942, 1004, 1021
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("cwe", "hardening"),
    [(321, True), (327, False), (798, True), (259, False), (1021, True), (1022, False)],
)
def test_a_finding_is_a_hardening_entry_when_its_cwe_is_in_the_table(
    cwe: int, *, hardening: bool
) -> None:
    entry = Finding(
        title="t",
        kind="k",
        cwe=cwe,
        location=Evidence(file="a.py", line=1),
        endpoint=None,
        reason="r",
        evidence=[],
    )

    assert entry.is_hardening is hardening
    assert (cwe in HARDENING_CWES) is hardening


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


def cell(verdict: str = "not_applicable", *places: tuple[str, int]) -> dict[str, Any]:
    return {"verdict": verdict, "evidence": [{"file": f, "line": n} for f, n in places]}


def stored(method: str = "POST", path: str = "/login", **cells: dict[str, Any]) -> dict[str, Any]:
    controls = {name: cell() for name in CONTROL_NAMES} | cells
    return {"method": method, "path": path, "kinds": ["login"], "controls": controls}


def table(*entries: dict[str, Any]) -> EndpointControls:
    return EndpointControls.model_validate({"endpoints": list(entries)})


def written(method: str = "POST", path: str = "/login", **cells: str) -> dict[str, Any]:
    controls = dict.fromkeys(CONTROL_NAMES, "not_applicable") | cells
    return {"method": method, "path": path, "kinds": ["login"], "controls": controls}


def answer(*entries: dict[str, Any]) -> EndpointControlsAnswer:
    return EndpointControlsAnswer.model_validate({"endpoints": list(entries)})


def read(parsed: EndpointControlsAnswer) -> tuple[EndpointControls, list[Issue]]:
    return EndpointControls.read_answer(parsed, [f"{e.method} {e.path}" for e in parsed.endpoints])


def test_endpoint_controls_round_trip_and_are_registered() -> None:
    data: dict[str, Any] = {
        "schema": "endpoint-controls/1",
        "endpoints": [stored(attempts=cell("missing", ("auth.py", 38)))],
    }

    result = EndpointControls.from_json(data)

    assert result.to_json() == data
    assert result.endpoints[0].controls.attempts.verdict == "missing"
    assert RESULT_SCHEMAS["endpoint-controls"] is EndpointControls


def test_the_thirteen_controls_are_in_the_stored_and_written_forms_alike() -> None:
    assert len(CONTROL_NAMES) == 13
    assert tuple(Controls.model_fields) == CONTROL_NAMES
    assert tuple(AnswerControls.model_fields) == CONTROL_NAMES


def test_a_stored_entry_without_one_control_is_rejected() -> None:
    entry = stored()
    del entry["controls"]["csrf"]

    with pytest.raises(ValidationError):
        table(entry)


def test_a_stored_entry_with_an_unknown_control_is_rejected() -> None:
    with pytest.raises(ValidationError):
        table(stored(speed=cell()))


@pytest.mark.parametrize("verdict", ["yes", "Present", ""])
def test_a_stored_verdict_is_one_of_three(verdict: str) -> None:
    with pytest.raises(ValidationError):
        table(stored(login=cell(verdict)))


def test_the_strict_function_schema_of_the_answer_is_closed_and_all_strings() -> None:
    parameters = convert_to_openai_tool(EndpointControlsAnswer, strict=True)["function"][
        "parameters"
    ]

    assert '"$ref"' not in json.dumps(parameters)
    objects = walk(parameters, {})
    assert len(objects) == 3
    for obj in objects:
        assert obj["additionalProperties"] is False
        assert set(obj["required"]) == set(obj["properties"])
    entry = parameters["properties"]["endpoints"]["items"]["properties"]
    assert set(entry) == {"method", "path", "kinds", "controls"}
    controls = entry["controls"]["properties"]
    assert tuple(controls) == CONTROL_NAMES
    assert {c["type"] for c in controls.values()} == {"string"}
    assert "default" not in json.dumps(parameters)


@pytest.mark.parametrize(
    ("text", "verdict", "places"),
    [
        ("not_applicable", "not_applicable", []),
        ("present a/b.py:41 a/b.py:52", "present", [("a/b.py", 41), ("a/b.py", 52)]),
        ("missing auth.py:38", "missing", [("auth.py", 38)]),
        ("  missing   auth.py:38\n", "missing", [("auth.py", 38)]),
        ("missing C:/src/auth.py:7", "missing", [("C:/src/auth.py", 7)]),
        ("present", "present", []),
        ("present routes/User Routes.php:42", "present", [("routes/User Routes.php", 42)]),
        ("present a b.py:3 c.py:4", "present", [("a b.py", 3), ("c.py", 4)]),
        ("present a.py:3\nc.py:4", "present", [("a.py", 3), ("c.py", 4)]),
        ("missing a.py:123456789", "missing", [("a.py", 123456789)]),
    ],
)
def test_a_readable_cell_becomes_a_verdict_and_evidence(
    text: str, verdict: str, places: list[tuple[str, int]]
) -> None:
    result, issues = read(answer(written(workflow=text)))

    assert issues == []
    assert result.endpoints[0].controls.workflow.model_dump() == cell(verdict, *places)


UNREADABLE = [
    "",
    "   ",
    "maybe",
    "Present auth.py:3",
    "missing auth.py",
    "missing :3",
    "missing auth.py:0",
    "missing auth.py:-1",
    "missing auth.py:x",
    "missing auth.py:3x",
    "missing auth.py:\u00b2",
    "auth.py:38",
    "missing auth.py:38, a.py",
    "present x.py:43abc",
    "present some words",
    "missing a.py:1234567890",
    "missing a.py:" + "9" * 5000,
]


@pytest.mark.parametrize("text", UNREADABLE)
def test_an_unreadable_cell_drops_its_entry_and_is_reported_with_the_endpoint(text: str) -> None:
    kept = written("GET", "/me", workflow="missing a.py:1")

    result, issues = read(
        answer(kept, written("POST", "/pay", workflow=text), written("GET", "/ping"))
    )

    assert [e.path for e in result.endpoints] == ["/me", "/ping"]
    [issue] = issues
    assert issue.where == "endpoints[1].controls.workflow"
    assert issue.message.startswith("POST /pay, workflow: ")
    assert repr(text) in issue.message
    assert "file:line" in issue.message
    assert "not_applicable" in issue.message
    assert "again" in issue.message


def test_each_unreadable_cell_of_one_entry_is_its_own_issue() -> None:
    result, issues = read(answer(written(login="nope", csrf="missing x"), written("GET", "/ping")))

    assert [e.path for e in result.endpoints] == ["/ping"]
    assert [i.where for i in issues] == [
        "endpoints[0].controls.login",
        "endpoints[0].controls.csrf",
    ]


def test_a_second_row_for_one_endpoint_in_one_answer_is_left_out_and_reported() -> None:
    result, issues = read(
        answer(
            written("GET", "/me", login="present a.py:1"),
            written("GET", "/ping"),
            written("get", "/me", login="missing a.py:2"),
        )
    )

    assert [e.path for e in result.endpoints] == ["/me", "/ping"]
    assert result.endpoints[0].controls.login.verdict == "present"
    [issue] = issues
    assert issue.where == "endpoints[2]"
    assert "get /me" in issue.message
    assert "twice" in issue.message
    assert "once" in issue.message


def test_merging_replaces_the_same_endpoint_keeps_the_rest_and_appends_new_ones() -> None:
    first = table(
        stored("GET", "/a", login=cell("present", ("a.py", 1))),
        stored("GET", "/b"),
        stored("GET", "/c"),
    )
    later = table(stored("GET", "/d"), stored("GET", "/b", login=cell("missing", ("b.py", 2))))

    merged = first.merged_with(later)

    assert [(e.method, e.path) for e in merged.endpoints] == [
        ("GET", "/a"),
        ("GET", "/b"),
        ("GET", "/c"),
        ("GET", "/d"),
    ]
    assert merged.endpoints[0].controls.login.verdict == "present"
    assert merged.endpoints[1].controls.login.verdict == "missing"
    assert first.endpoints[1].controls.login.verdict == "not_applicable"


def test_merging_treats_another_placeholder_name_as_the_same_endpoint() -> None:
    first = table(stored("get", "/users/{id}"))
    later = table(stored("GET", "/users/{user_id}", login=cell("missing", ("u.py", 3))))

    merged = first.merged_with(later)

    assert len(merged.endpoints) == 1
    assert merged.endpoints[0].path == "/users/{user_id}"
    assert merged.endpoints[0].controls.login.verdict == "missing"


def test_the_endpoint_key_ignores_case_and_placeholder_names() -> None:
    assert endpoint_key(" post", "/a/{x}/b/") == endpoint_key("POST", "/a/{y}/b")
    assert endpoint_key("GET", "/files/{x}.json") == ("GET", "/files/{}.json")
    assert endpoint_key("GET", "/a") != endpoint_key("POST", "/a")


def earlier_with(*routes: tuple[str, str]) -> dict[str, Any]:
    listed = [{**ENDPOINT, "method": method, "path": path} for method, path in routes]
    return {"endpoints": Endpoints.model_validate({"endpoints": listed}).to_json()}


def test_the_wanted_entries_are_the_listed_endpoints_as_listed_each_once_in_order() -> None:
    earlier = earlier_with(
        ("GET", "/users/{id}"), ("POST", "/users"), ("GET", "/users/{user_id}"), ("GET", "/a")
    )
    earlier["other"] = {"schema": "report/1", "text": "GET /ignored"}
    earlier["more"] = earlier_with(("DELETE", "/users/{id}"), ("POST", "/users/"))["endpoints"]

    assert EndpointControls.wanted(earlier) == [
        "GET /users/{id}",
        "POST /users",
        "GET /a",
        "DELETE /users/{id}",
    ]


def test_nothing_is_wanted_when_no_earlier_result_lists_endpoints() -> None:
    assert EndpointControls.wanted({}) == []
    assert EndpointControls.wanted({"report": {"schema": "report/1", "text": "t"}}) == []
    assert EndpointControls.wanted(earlier_with()) == []


def test_left_out_names_the_wanted_endpoints_that_have_no_entry_in_wanted_order() -> None:
    wanted = ["GET /users/{id}", "POST /users", "GET /a", "DELETE /users/{id}"]
    result = table(stored("post", "/users/"), stored("GET", "/users/{user_id}"))

    assert result.left_out(wanted) == ["GET /a", "DELETE /users/{id}"]
    assert table().left_out(wanted) == wanted
    assert result.left_out([]) == []


def test_the_left_out_issue_of_the_check_is_reported_where_the_result_says_it_is() -> None:
    earlier = earlier_with(("GET", "/a"), ("GET", "/b"))
    wanted = EndpointControls.wanted(earlier)

    partial = table(stored("GET", "/a"))
    complete = table(stored("GET", "/a"), stored("GET", "/b"))

    def at_list(result: EndpointControls) -> list[Issue]:
        return [
            issue
            for issue in check_result(result, earlier, lambda path: 100)
            if issue.where == EndpointControls.list_where
        ]

    left_out_issues = at_list(partial)
    assert len(left_out_issues) == 1
    assert partial.left_out(wanted) == ["GET /b"]
    assert "GET /b" in left_out_issues[0].message
    assert at_list(complete) == []
    assert complete.left_out(wanted) == []


def test_a_row_for_an_endpoint_that_was_not_asked_for_is_left_out_and_reported() -> None:
    result, issues = EndpointControls.read_answer(
        answer(written("GET", "/me"), written("GET", "/ghost"), written("POST", "/users/{id}")),
        ["GET /me", "POST /users/{user_id}"],
    )

    assert [e.path for e in result.endpoints] == ["/me", "/users/{id}"]
    [issue] = issues
    assert issue.where == "endpoints[1]"
    assert "GET /ghost" in issue.message
    assert "only the endpoints muninn names" in issue.message


def test_earlier_listed_endpoints_keep_the_first_spelling_of_each() -> None:
    earlier = earlier_with(("GET", "/users/{id}"), ("POST", "/users"))
    earlier["more"] = earlier_with(("GET", "/users/{user_id}"), ("GET", "/a"))["endpoints"]

    listed = earlier_listed(earlier)

    assert listed is not None
    assert [(e.method, e.path) for e in listed.values()] == [
        ("GET", "/users/{id}"),
        ("POST", "/users"),
        ("GET", "/a"),
    ]
    assert earlier_listed({}) is None
    assert earlier_listed({"report": {"schema": "report/1", "text": "t"}}) is None


def test_a_listed_method_or_path_with_stray_spaces_gives_a_clean_name_and_key() -> None:
    earlier = earlier_with((" GET", "/a"), ("POST ", " /b "))

    wanted = EndpointControls.wanted(earlier)

    assert wanted == ["GET /a", "POST /b"]
    assert table(stored("GET", "/a")).left_out([" GET /a", "POST  /b"]) == ["POST  /b"]


def controls_table(*entries: dict[str, Any]) -> EndpointControls:
    return EndpointControls.model_validate({"endpoints": list(entries)})


def controlled_endpoint(path: str, kinds: list[str], **cells: dict[str, Any]) -> dict[str, Any]:
    quiet = {"verdict": "not_applicable", "evidence": []}
    return {
        "method": "GET",
        "path": path,
        "kinds": kinds,
        "controls": dict.fromkeys(CONTROL_NAMES, quiet) | cells,
    }


def test_a_result_is_shown_to_later_nodes_whole_by_default() -> None:
    result = Endpoints.model_validate({"endpoints": [ENDPOINT]})

    assert result.for_later_nodes() == result.to_json()


def test_later_nodes_see_only_the_missing_cells_of_a_controls_table() -> None:
    table = controls_table(
        controlled_endpoint(
            "/items/{id}",
            ["read"],
            login={"verdict": "present", "evidence": [PLACE]},
            ownership={
                "verdict": "missing",
                "evidence": [{"file": "app.py", "line": 7}, {"file": "db.py", "line": 30}],
            },
            injection={"verdict": "missing", "evidence": [{"file": "db.py", "line": 31}]},
        ),
        controlled_endpoint("/health", ["other", "read"]),
    )

    assert table.for_later_nodes() == {
        "schema": "endpoint-controls/1",
        "endpoints": [
            {
                "method": "GET",
                "path": "/items/{id}",
                "kinds": ["read"],
                "missing": {"ownership": ["app.py:7", "db.py:30"], "injection": ["db.py:31"]},
            },
            {"method": "GET", "path": "/health", "kinds": ["other", "read"], "missing": {}},
        ],
    }


def test_the_cwes_of_the_controls_are_given_for_exactly_the_control_names() -> None:
    assert set(CONTROL_CWES) == set(CONTROL_NAMES)
    assert all(CONTROL_CWES[name] for name in CONTROL_NAMES)


def found(file: str, line: int, cwe: int = 89, title: str = "t") -> Finding:
    place = {"file": file, "line": line}
    return Finding.model_validate(
        {
            "title": title,
            "kind": "k",
            "cwe": cwe,
            "location": place,
            "endpoint": None,
            "reason": "r",
            "evidence": [place],
        }
    )


def as_findings(*findings: Finding) -> Findings:
    return Findings(findings=list(findings))


def anywhere(cited: Evidence) -> bool:
    return True


def merged(
    kept: list[Finding], later: list[Finding], in_source: InSource = anywhere
) -> list[tuple[str, int, int]]:
    result = as_findings(*kept).with_later_pass(as_findings(*later), in_source)
    return [(f.location.file, f.location.line, f.cwe) for f in result.findings]


def test_only_findings_can_merge_passes() -> None:
    assert [name for name, schema in RESULT_SCHEMAS.items() if schema.merges_passes] == ["findings"]


@pytest.mark.parametrize(
    ("line", "count"),
    [(100, 1), (110, 1), (90, 1), (111, 2), (89, 2)],
)
def test_a_later_finding_within_ten_lines_of_a_kept_one_is_dropped(line: int, count: int) -> None:
    result = merged([found("a.py", 100)], [found("a.py", line)])

    assert len(result) == count


def test_a_different_cwe_or_file_is_a_different_finding() -> None:
    result = merged([found("a.py", 100)], [found("a.py", 100, cwe=79), found("b.py", 100)])

    assert result == [("a.py", 100, 89), ("a.py", 100, 79), ("b.py", 100, 89)]


@pytest.mark.parametrize("spelling", ["./a.py", "/a.py", "a.py", ".//./a.py"])
def test_files_are_compared_by_their_normal_form(spelling: str) -> None:
    assert merged([found("a.py", 5)], [found(spelling, 5)]) == [("a.py", 5, 89)]


def test_a_path_that_only_normalizes_with_dot_dot_is_a_different_file() -> None:
    assert len(merged([found("a.py", 5)], [found("b/../a.py", 5)])) == 2


@pytest.mark.parametrize("spelling", ["a\\b.py", "./a/b.py", "/a/b.py"])
def test_backslashes_and_leading_dots_and_slashes_do_not_make_a_new_file(spelling: str) -> None:
    assert merged([found("a/b.py", 5)], [found(spelling, 5)]) == [("a/b.py", 5, 89)]


def test_the_first_passs_finding_is_the_one_kept() -> None:
    first, again = found("a.py", 5, title="first"), found("./a.py", 7, title="again")

    result = as_findings(first).with_later_pass(as_findings(again), anywhere)

    assert [f.title for f in result.findings] == ["first"]


def test_findings_of_the_same_pass_keep_each_other() -> None:
    result = merged([found("a.py", 5)], [found("b.py", 20), found("b.py", 22)])

    assert result == [("a.py", 5, 89), ("b.py", 20, 89), ("b.py", 22, 89)]


def test_three_passes_merge_from_left_to_right() -> None:
    first = as_findings(found("a.py", 5))
    second = as_findings(found("a.py", 16), found("a.py", 40))
    third = as_findings(found("a.py", 3), found("a.py", 20), found("a.py", 45), found("a.py", 80))

    result = first.with_later_pass(second, anywhere).with_later_pass(third, anywhere)

    assert [f.location.line for f in result.findings] == [5, 16, 40, 80]


def test_a_result_type_that_cannot_merge_passes_says_so() -> None:
    with pytest.raises(NotImplementedError, match="endpoints/2"):
        Endpoints(endpoints=[]).with_later_pass(Endpoints(endpoints=[]), anywhere)


@pytest.mark.parametrize(
    "path",
    [
        "a.py",
        "./a.py",
        "/a.py",
        ".//a.py",
        "./././a.py",
        "/./a.py",
        "a\\b.py",
        ".\\a.py",
        "\\a.py",
        "a/./b.py",
        "../a.py",
        "",
        "./",
        "/",
        "//srv/a.py",
    ],
)
def test_the_file_normal_form_matches_the_benchmark_scoring(path: str) -> None:
    assert normalized_file(path) == normalize_file(path)


def only_in(*files: str) -> InSource:
    return lambda cited: cited.file in files


def test_a_kept_finding_that_is_not_in_the_source_does_not_suppress_a_later_one() -> None:
    result = merged(
        [found("/pkg/api.py", 10)], [found("pkg/api.py", 10)], in_source=only_in("pkg/api.py")
    )

    assert result == [("/pkg/api.py", 10, 89), ("pkg/api.py", 10, 89)]


def test_a_kept_finding_that_is_in_the_source_still_suppresses_a_later_one() -> None:
    result = merged(
        [found("pkg/api.py", 10)], [found("/pkg/api.py", 12)], in_source=only_in("pkg/api.py")
    )

    assert result == [("pkg/api.py", 10, 89)]


def test_the_source_is_consulted_only_for_a_kept_finding_that_matches_a_later_one() -> None:
    asked: list[Evidence] = []

    def counting(cited: Evidence) -> bool:
        asked.append(cited)
        return True

    result = merged(
        [found("b.py", 10), found("c.py", 10), found("a.py", 10)],
        [found("a.py", 12)],
        in_source=counting,
    )

    assert result == [("b.py", 10, 89), ("c.py", 10, 89), ("a.py", 10, 89)]
    assert [cited.file for cited in asked] == ["a.py"]


def test_a_later_finding_that_is_not_in_the_source_is_dropped_when_a_kept_one_in_it_matches() -> (
    None
):
    result = merged(
        [found("pkg/api.py", 10)], [found("/pkg/api.py", 10)], in_source=only_in("pkg/api.py")
    )

    assert result == [("pkg/api.py", 10, 89)]


def lacking(**cells: str) -> list[tuple[str, str]]:
    entry = stored(
        "GET", "/orders/{id}", **{name: cell(verdict) for name, verdict in cells.items()}
    )
    return [(e.method, e.path) for e in table(entry).lacking_authorization()]


@pytest.mark.parametrize("login", ["missing", "not_applicable"])
@pytest.mark.parametrize("ownership", ["present", "missing", "not_applicable"])
@pytest.mark.parametrize("role", ["present", "missing", "not_applicable"])
def test_an_endpoint_without_a_login_is_never_said_to_lack_authorization(
    login: str, ownership: str, role: str
) -> None:
    assert lacking(login=login, ownership=ownership, role=role) == []


@pytest.mark.parametrize(
    ("ownership", "role"),
    [
        ("missing", "present"),
        ("missing", "not_applicable"),
        ("present", "missing"),
        ("not_applicable", "missing"),
        ("missing", "missing"),
    ],
)
def test_a_login_with_a_missing_ownership_or_role_check_lacks_authorization(
    ownership: str, role: str
) -> None:
    assert lacking(login="present", ownership=ownership, role=role) == [("GET", "/orders/{id}")]


@pytest.mark.parametrize(
    ("ownership", "role"),
    [("present", "present"), ("present", "not_applicable"), ("not_applicable", "not_applicable")],
)
def test_a_login_with_no_missing_ownership_or_role_check_does_not_lack_authorization(
    ownership: str, role: str
) -> None:
    assert lacking(login="present", ownership=ownership, role=role) == []


def test_a_missing_control_other_than_ownership_and_role_does_not_lack_authorization() -> None:
    assert lacking(login="present", injection="missing", csrf="missing") == []


def test_only_the_endpoints_that_lack_authorization_are_returned_in_table_order() -> None:
    result = table(
        stored("GET", "/a", login=cell("present"), role=cell("missing")),
        stored("GET", "/b", login=cell("present"), role=cell("present")),
        stored("PUT", "/c", login=cell("present"), ownership=cell("missing")),
    )

    assert [(e.method, e.path) for e in result.lacking_authorization()] == [
        ("GET", "/a"),
        ("PUT", "/c"),
    ]


def listed_endpoint(path: str, summary: str = "s", method: str = "GET") -> dict[str, Any]:
    return {**ENDPOINT, "method": method, "path": path, "summary": summary}


def as_endpoints(*entries: dict[str, Any]) -> Endpoints:
    return Endpoints.model_validate({"endpoints": list(entries)})


def paths(result: Endpoints) -> list[tuple[str, str]]:
    return [(e.path, e.summary) for e in result.endpoints]


@pytest.mark.parametrize(
    ("where", "entry"),
    [
        ("endpoints[70].path", ("endpoints", 70)),
        ("findings[3].location", ("findings", 3)),
        ("reports[0].finding", ("reports", 0)),
        ("endpoints[2].parameters[1]", ("endpoints", 2)),
        ("endpoints[12]", ("endpoints", 12)),
        ("endpoints", None),
        ("reports", None),
        ("", None),
    ],
)
def test_an_issue_flags_the_entry_its_position_starts_with(
    where: str, entry: tuple[str, int] | None
) -> None:
    assert Issue(where, "m").entry() == entry


def test_passing_entries_the_later_result_lacks_are_put_back_in_the_order_of_the_earlier_one() -> (
    None
):
    earlier = as_endpoints(
        listed_endpoint("/a"), listed_endpoint("/b"), listed_endpoint("/c"), listed_endpoint("/d")
    )
    later = as_endpoints(listed_endpoint("/d", "again"), listed_endpoint("/e"))

    result = later.with_passing_entries_of(earlier, {("endpoints", 1)})

    assert paths(result) == [("/a", "s"), ("/c", "s"), ("/d", "again"), ("/e", "s")]


def test_the_entries_of_the_later_result_take_the_place_of_the_earlier_entries_they_repeat() -> (
    None
):
    earlier = as_endpoints(listed_endpoint("/a"), listed_endpoint("/b"), listed_endpoint("/c"))
    later = as_endpoints(listed_endpoint("/c", "again"), listed_endpoint("/a", "again"))

    result = later.with_passing_entries_of(earlier, set())

    assert paths(result) == [("/a", "again"), ("/b", "s"), ("/c", "again")]


def test_a_flagged_entry_the_later_result_corrects_is_taken_from_the_later_result() -> None:
    earlier = as_endpoints(listed_endpoint("/a", "wrong"), listed_endpoint("/b"))
    later = as_endpoints(listed_endpoint("/a", "right"))

    result = later.with_passing_entries_of(earlier, {("endpoints", 0)})

    assert paths(result) == [("/a", "right"), ("/b", "s")]


def test_nothing_is_put_back_when_the_later_result_lacks_only_flagged_entries() -> None:
    earlier = as_endpoints(listed_endpoint("/a"), listed_endpoint("/b"), listed_endpoint("/c"))
    later = as_endpoints(listed_endpoint("/c"), listed_endpoint("/a"))

    assert later.with_passing_entries_of(earlier, {("endpoints", 1)}) is later
    assert later.with_passing_entries_of(earlier, {("endpoints", 1), ("findings", 0)}) is later


def test_every_entry_of_the_later_result_with_the_same_identity_is_kept_once() -> None:
    earlier = as_endpoints(listed_endpoint("/a"), listed_endpoint("/b"), listed_endpoint("/c"))
    later = as_endpoints(listed_endpoint("/b", "one"), listed_endpoint("/b", "two"))

    result = later.with_passing_entries_of(earlier, set())

    assert paths(result) == [("/a", "s"), ("/b", "one"), ("/b", "two"), ("/c", "s")]


def test_the_entry_count_of_the_merged_result_counts_what_was_put_back() -> None:
    earlier = as_endpoints(listed_endpoint("/a"), listed_endpoint("/b"), listed_endpoint("/c"))
    later = as_endpoints(listed_endpoint("/b"))

    result = later.with_passing_entries_of(earlier, set())

    assert result.entry_count() - later.entry_count() == 2


def test_endpoints_are_the_same_endpoint_by_method_and_path_with_the_placeholder_name_erased() -> (
    None
):
    earlier = as_endpoints(listed_endpoint("/users/{id}", "old"), listed_endpoint("/users"))
    later = as_endpoints(listed_endpoint("/users/{user_id}", "new"))

    result = later.with_passing_entries_of(earlier, set())

    assert paths(result) == [("/users/{user_id}", "new"), ("/users", "s")]


def test_an_authenticated_endpoint_is_the_same_endpoint_by_method_and_path() -> None:
    def entry(method: str, path: str, reason: str) -> dict[str, Any]:
        return {
            "method": method,
            "path": path,
            "access": "public",
            "reason": reason,
            "found_by": "agent",
            "evidence": [PLACE],
        }

    earlier = EndpointAuth.model_validate(
        {"endpoints": [entry("GET", "/x/{a}", "old"), entry("POST", "/x/{a}", "old")]}
    )
    later = EndpointAuth.model_validate({"endpoints": [entry("get", "/x/{b}", "new")]})

    result = later.with_passing_entries_of(earlier, set())

    assert [(e.method, e.reason) for e in result.endpoints] == [("get", "new"), ("POST", "old")]


def test_a_finding_is_the_same_finding_by_file_line_and_cwe_and_not_by_its_words() -> None:
    earlier = as_findings(
        found("./app.py", 5, title="old"), found("app.py", 9), found("app.py", 5, cwe=79)
    )
    later = as_findings(found("app.py", 5, title="new"))

    result = later.with_passing_entries_of(earlier, {("findings", 1)})

    assert [(f.location.file, f.location.line, f.cwe, f.title) for f in result.findings] == [
        ("app.py", 5, 89, "new"),
        ("app.py", 5, 79, "t"),
    ]


def test_a_finding_report_is_the_same_report_by_the_number_of_its_finding() -> None:
    def report(finding: int, impact: str) -> dict[str, Any]:
        return {**REPORT, "finding": finding, "impact": impact}

    earlier = FindingReports.model_validate(
        {"reports": [report(1, "old"), report(2, "old"), report(3, "old")]}
    )
    later = FindingReports.model_validate({"reports": [report(2, "new")]})

    result = later.with_passing_entries_of(earlier, {("reports", 2)})

    assert [(r.finding, r.impact) for r in result.reports] == [(1, "old"), (2, "new")]


class Names(NodeResult):
    name: ClassVar[str] = "names"
    version: ClassVar[int] = 1

    names: list[str]


def test_an_entry_with_no_named_identity_is_the_same_entry_only_when_it_is_equal() -> None:
    earlier = Names(names=["a", "b", "c"])
    later = Names(names=["c", "b2"])

    result = later.with_passing_entries_of(earlier, {("names", 1)})

    assert result.names == ["a", "c", "b2"]
