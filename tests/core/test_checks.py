import posixpath
from typing import Any

import pytest

from muninn.core.checks import Issue, check_result
from muninn.core.models import JsonObject
from muninn.core.results import EndpointAuth, Endpoints, Findings, Report

SOURCE = {"app.py": 20, "spec/openapi.yaml": 300}


def lines(path: str) -> int | None:
    return SOURCE.get(path)


def member(name: str, line: int = 5, file: str = "app.py", at: str | None = None) -> JsonObject:
    found: JsonObject = {
        "name": name,
        "type": "integer",
        "required": True,
        "description": "d",
        "evidence": [{"file": file, "line": line}],
    }
    return found if at is None else {**found, "in": at}


def listed(method: str = "GET", path: str = "/users/{user_id}", **changes: Any) -> JsonObject:
    endpoint: JsonObject = {
        "method": method,
        "path": path,
        "summary": "s",
        "evidence": [{"file": "app.py", "line": 3}],
        "parameters": [member("user_id", at="path")],
        "request_body": {"media_type": "application/json", "fields": [member("address.city")]},
    }
    return {**endpoint, **changes}


def endpoints(*entries: JsonObject) -> Endpoints:
    return Endpoints.model_validate({"endpoints": list(entries)})


def judged(method: str = "GET", path: str = "/users/{user_id}", line: int = 3) -> JsonObject:
    return {
        "method": method,
        "path": path,
        "access": "public",
        "reason": "r",
        "found_by": "agent",
        "evidence": [{"file": "app.py", "line": line}],
    }


def auth(*entries: JsonObject) -> EndpointAuth:
    return EndpointAuth.model_validate({"endpoints": list(entries)})


def found(title: str = "SQL injection", line: int = 5, cwe: int = 89, **changes: Any) -> JsonObject:
    finding: JsonObject = {
        "title": title,
        "kind": "sql_injection",
        "cwe": cwe,
        "location": {"file": "app.py", "line": line},
        "endpoint": {"method": "GET", "path": "/users/{user_id}"},
        "reason": "r",
        "evidence": [{"file": "app.py", "line": 3}],
    }
    return {**finding, **changes}


def findings(*entries: JsonObject) -> Findings:
    return Findings.model_validate({"findings": list(entries)})


def places(issues: list[Issue]) -> list[str]:
    return [issue.where for issue in issues]


def test_a_clean_endpoints_result_has_no_issues() -> None:
    result = endpoints(
        listed(), listed("POST", "/users", parameters=[]), listed("GET", "/", parameters=[])
    )

    assert check_result(result, {}, lines) == []


@pytest.mark.parametrize("method", ["get", "GET, DELETE", "FETCH", ""])
def test_a_method_must_be_one_upper_case_http_method(method: str) -> None:
    issues = check_result(endpoints(listed(), listed(method, "/users", parameters=[])), {}, lines)

    assert places(issues) == ["endpoints[1].method"]


@pytest.mark.parametrize(
    "path",
    [
        "/users/<int:user_id>",
        "/users/<user_id>",
        "/users/:user_id",
        "/users/{user_id:int}",
        "/users/{}",
        "/users/{user_id",
        "users/{user_id}",
        "/users/{user_id}?full=1",
    ],
)
def test_a_path_must_be_in_openapi_notation(path: str) -> None:
    issues = check_result(endpoints(listed(path=path)), {}, lines)

    assert places(issues) == ["endpoints[0].path"]


def test_openapi_notation_allows_a_parameter_inside_a_segment() -> None:
    result = endpoints(listed(path="/files/{user_id}.json"))

    assert check_result(result, {}, lines) == []


def test_a_renamed_parameter_inside_a_segment_is_still_the_same_endpoint() -> None:
    twice = endpoints(
        listed(path="/files/{user_id}.json"),
        listed(path="/files/{name}.json", parameters=[member("name", at="path")]),
    )
    kept = auth(judged(path="/files/{name}.json"))
    earlier = {"endpoints": endpoints(listed(path="/files/{user_id}.json")).to_json()}

    assert places(check_result(twice, {}, lines)) == ["endpoints[1]"]
    assert check_result(kept, earlier, lines) == []


def test_the_same_method_and_path_twice_is_one_issue_at_the_repeat() -> None:
    result = endpoints(
        listed(), listed("POST", "/users/{user_id}"), listed(path="/users/{user_id}/")
    )

    assert places(check_result(result, {}, lines)) == ["endpoints[2]"]


def test_every_path_placeholder_needs_a_path_parameter_and_the_reverse() -> None:
    missing = listed(path="/users/{user_id}/orders/{order_id}")
    extra = listed(
        "POST",
        "/users",
        parameters=[member("user_id", at="path"), member("q", at="query")],
    )

    issues = check_result(endpoints(missing, extra), {}, lines)

    assert places(issues) == ["endpoints[0].parameters", "endpoints[1].parameters[0]"]
    assert "order_id" in issues[0].message
    assert "user_id" in issues[1].message


def test_evidence_must_name_a_source_file_and_a_line_inside_it() -> None:
    entry = listed(
        evidence=[{"file": "app.py", "line": 21}, {"file": "spec/openapi.yaml", "line": 300}],
        parameters=[member("user_id", file="gone.py", at="path")],
        request_body={
            "media_type": "application/json",
            "fields": [member("a"), member("b", line=99)],
        },
    )

    issues = check_result(endpoints(entry), {}, lines)

    assert places(issues) == [
        "endpoints[0].evidence[0]",
        "endpoints[0].parameters[0].evidence[0]",
        "endpoints[0].request_body.fields[1].evidence[0]",
    ]


def test_a_clean_endpoint_auth_result_has_no_issues() -> None:
    earlier = {"endpoints": endpoints(listed(), listed("POST", "/users", parameters=[])).to_json()}

    result = auth(judged(path="/users/<int:id>"), judged("POST", "/users"), judged("GET", "/x"))

    assert check_result(result, earlier, lines) == []


def test_endpoint_auth_checks_evidence_and_repeats() -> None:
    result = auth(judged(line=21), judged("POST", "/a"), judged("post", "/a/"))

    assert places(check_result(result, {}, lines)) == ["endpoints[0].evidence[0]", "endpoints[2]"]


def test_endpoint_auth_must_keep_every_endpoint_of_the_earlier_list() -> None:
    earlier = {
        "list": {"schema": "files/1", "files": []},
        "endpoints": endpoints(listed(), listed("DELETE", "/users/{user_id}")).to_json(),
    }

    issues = check_result(auth(judged()), earlier, lines)

    assert places(issues) == ["endpoints"]
    assert "DELETE /users/{user_id}" in issues[0].message


def test_a_schema_without_checks_has_no_issues() -> None:
    assert check_result(Report(text="anything"), {}, lines) == []


def test_a_clean_findings_result_has_no_issues() -> None:
    earlier = {"endpoints": endpoints(listed()).to_json()}
    result = findings(found(), found("Open admin", 6, 306, endpoint=None, evidence=[]))

    assert check_result(result, earlier, lines) == []
    assert check_result(findings(), earlier, lines) == []


def test_findings_location_and_evidence_must_name_a_source_line() -> None:
    result = findings(
        found(
            line=21,
            evidence=[{"file": "gone.py", "line": 1}, {"file": "app.py", "line": 20}],
        ),
        found(line=7, cwe=79, location={"file": "gone.py", "line": 1}),
    )

    issues = check_result(result, {}, lines)

    assert places(issues) == [
        "findings[0].location",
        "findings[0].evidence[0]",
        "findings[1].location",
    ]
    assert "past the end of app.py" in issues[0].message


def test_a_finding_endpoint_must_be_in_an_earlier_endpoint_list() -> None:
    earlier = {
        "endpoints": endpoints(listed()).to_json(),
        "auth": auth(judged("POST", "/login")).to_json(),
    }
    result = findings(
        found(endpoint={"method": "get", "path": "/users/<int:id>"}),
        found(line=6, endpoint={"method": "POST", "path": "/login"}),
        found(line=7, endpoint={"method": "DELETE", "path": "/users/{user_id}"}),
    )

    issues = check_result(result, earlier, lines)

    assert places(issues) == ["findings[2].endpoint"]
    assert "DELETE /users/{user_id}" in issues[0].message


def test_the_endpoint_of_a_finding_is_not_checked_without_an_earlier_list() -> None:
    earlier = {"list": {"schema": "files/1", "files": []}}
    result = findings(found(endpoint={"method": "GET", "path": "/anything"}))

    assert check_result(result, earlier, lines) == []
    assert check_result(result, {}, lines) == []


def test_an_empty_earlier_endpoint_list_still_checks_the_endpoint_of_a_finding() -> None:
    earlier = {"endpoints": endpoints().to_json()}
    result = findings(found(endpoint={"method": "GET", "path": "/invented"}))

    assert places(check_result(result, earlier, lines)) == ["findings[0].endpoint"]


def test_the_same_file_written_two_ways_is_still_a_repeat() -> None:
    result = findings(found(), found(location={"file": "./app.py", "line": 5}))

    def sandbox_lines(path: str) -> int | None:
        return lines(posixpath.normpath(path))

    assert places(check_result(result, {}, sandbox_lines)) == ["findings[1]"]


def test_the_same_location_and_cwe_twice_is_one_issue_at_the_repeat() -> None:
    result = findings(
        found(),
        found("Again", 5, 89, endpoint=None),
        found("Other flaw", 5, 79),
        found("Other line", 6, 89),
    )

    issues = check_result(result, {}, lines)

    assert places(issues) == ["findings[1]"]
    assert "findings[0]" in issues[0].message
