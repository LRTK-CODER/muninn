import posixpath
from typing import Any

import pytest

from muninn.core.checks import Issue, check_result
from muninn.core.models import JsonObject
from muninn.core.results import (
    CONTROL_NAMES,
    EndpointAuth,
    EndpointControls,
    Endpoints,
    FindingReports,
    Findings,
    Report,
)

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


def test_an_endpoints_result_without_endpoints_has_one_issue_at_the_list() -> None:
    assert places(check_result(endpoints(), {}, lines)) == ["endpoints"]
    assert check_result(endpoints(listed()), {}, lines) == []


def said_pairs(count: int) -> str:
    return "\n".join(f"- GET /r{number}" for number in range(count))


def listed_routes(count: int) -> Endpoints:
    return endpoints(*(listed("GET", f"/r{number}", parameters=[]) for number in range(count)))


def test_a_short_endpoints_list_after_a_message_naming_many_has_one_issue_with_both_numbers() -> (
    None
):
    issues = check_result(listed_routes(3), {}, lines, said_pairs(12))

    assert places(issues) == ["endpoints"]
    assert "names 12 endpoints" in issues[0].message
    assert "9 of them are missing" in issues[0].message
    assert "structured answer itself" in issues[0].message


@pytest.mark.parametrize(
    ("said", "entries", "flagged"),
    [(12, 10, []), (12, 9, ["endpoints"]), (10, 7, ["endpoints"]), (9, 1, [])],
)
def test_the_short_list_issue_needs_ten_named_pairs_and_under_80_percent_as_many_entries(
    said: int, entries: int, flagged: list[str]
) -> None:
    issues = check_result(listed_routes(entries), {}, lines, said_pairs(said))

    assert places(issues) == flagged, (said, entries)


def test_an_empty_endpoints_list_gets_only_the_empty_issue_after_a_long_message() -> None:
    [issue] = check_result(endpoints(), {}, lines, said_pairs(12))

    assert "lists no endpoint" in issue.message


def test_the_short_list_issue_needs_a_message_to_count() -> None:
    assert check_result(listed_routes(1), {}, lines) == []
    assert check_result(listed_routes(1), {}, lines, None) == []


def test_the_short_list_check_counts_the_named_endpoints_the_result_holds_not_its_entries() -> None:
    unrelated = [listed("GET", f"/other{number}", parameters=[]) for number in range(7)]
    heads = [listed("HEAD", f"/r{number}", parameters=[]) for number in range(7)]
    held = [listed("GET", f"/r{number}", parameters=[]) for number in range(3)]

    for padding in (unrelated, heads):
        issues = check_result(endpoints(*held, *padding), {}, lines, said_pairs(12))

        assert places(issues) == ["endpoints"], padding[0]


def test_a_named_endpoint_spelled_with_another_placeholder_is_in_the_result() -> None:
    said = "\n".join(f"GET /r{number}/<int:id>" for number in range(12))
    held = [
        listed("GET", f"/r{number}/{{pk}}", parameters=[member("pk", at="path")])
        for number in range(12)
    ]

    assert check_result(endpoints(*held), {}, lines, said) == []


def test_the_short_list_issue_names_the_missing_endpoints_and_no_more_than_ten() -> None:
    [issue] = check_result(listed_routes(5), {}, lines, said_pairs(20))

    assert "15 of them" in issue.message
    assert "GET /r5" in issue.message
    assert "GET /r14" in issue.message
    assert "GET /r15" not in issue.message
    assert "GET /r4" not in issue.message


def test_the_short_list_issue_does_not_ask_for_an_endpoint_the_node_ruled_out() -> None:
    [issue] = check_result(listed_routes(3), {}, lines, said_pairs(12))

    assert "every endpoint the service serves" in issue.message
    assert "only to rule it out" in issue.message
    assert "every endpoint of that message" not in issue.message
    assert "a list in an earlier message does not count" in issue.message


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


V3 = "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"
V4 = "CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N"


def written(number: int = 1, title: str = "SQL injection", **changes: Any) -> JsonObject:
    report: JsonObject = {
        "finding": number,
        "title": title,
        "cvss_v3_1": V3,
        "cvss_v4_0": V4,
        "cvss_reason": "No login is needed.",
        "impact": "An attacker reads every user.",
        "reproduction": "GET /users/1",
        "remediation": "Bind user_id in app.py.",
    }
    return {**report, **changes}


def reports(*entries: JsonObject) -> FindingReports:
    return FindingReports.model_validate({"reports": list(entries)})


TWO_FINDINGS = {"vulnerabilities": findings(found(), found("Open admin", 6, 306)).to_json()}


def test_a_clean_finding_reports_result_has_no_issues() -> None:
    result = reports(written(), written(2, "Open admin"))

    assert check_result(result, TWO_FINDINGS, lines) == []


def test_no_findings_and_no_reports_is_clean() -> None:
    earlier = {"vulnerabilities": findings().to_json()}

    assert check_result(reports(), earlier, lines) == []
    assert check_result(reports(), {}, lines) == []


def test_a_report_for_a_number_that_is_not_a_finding_is_an_issue() -> None:
    result = reports(written(), written(2, "Open admin"), written(3, "Invented"), written(9))

    issues = check_result(result, TWO_FINDINGS, lines)

    assert places(issues) == ["reports[2].finding", "reports[3].finding"]
    assert "1 to 2" in issues[0].message


def test_reports_without_findings_are_issues() -> None:
    earlier = {"vulnerabilities": findings().to_json()}

    assert places(check_result(reports(written()), earlier, lines)) == ["reports[0].finding"]
    assert places(check_result(reports(written()), {}, lines)) == ["reports[0].finding"]


def test_the_last_findings_result_is_the_one_the_reports_follow() -> None:
    earlier = {
        "first": findings(found(), found("Open admin", 6, 306)).to_json(),
        "last": findings(found("Weak token")).to_json(),
    }

    issues = check_result(
        reports(written(1, "Weak token"), written(2, "Open admin")), earlier, lines
    )

    assert places(issues) == ["reports[1].finding"]


def test_a_second_report_for_a_finding_is_one_issue_at_the_repeat() -> None:
    result = reports(written(), written(), written(2, "Open admin"))

    issues = check_result(result, TWO_FINDINGS, lines)

    assert places(issues) == ["reports[1].finding"]
    assert "reports[0]" in issues[0].message


def test_a_report_title_must_equal_the_title_of_its_finding() -> None:
    result = reports(written(), written(2, "open admin"))

    issues = check_result(result, TWO_FINDINGS, lines)

    assert places(issues) == ["reports[1].title"]
    assert "'Open admin'" in issues[0].message


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cvss_v3_1", "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H"),
        ("cvss_v3_1", V4),
        ("cvss_v4_0", V3),
        ("cvss_v4_0", "CVSS:4.0/AV:Z/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N"),
    ],
)
def test_each_cvss_vector_must_be_a_base_vector_of_its_version(field: str, value: str) -> None:
    changes: dict[str, Any] = {field: value}
    result = reports(written(**changes), written(2, "Open admin"))

    issues = check_result(result, TWO_FINDINGS, lines)

    assert places(issues) == [f"reports[0].{field}"]
    assert issues[0].message


def test_a_vector_issue_carries_the_message_of_the_cvss_check() -> None:
    result = reports(written(cvss_v3_1="CVSS:3.1/AV:N"), written(2, "Open admin"))

    [issue] = check_result(result, TWO_FINDINGS, lines)

    assert "missing base metrics: AC, PR, UI, S, C, I, A" in issue.message


@pytest.mark.parametrize("field", ["cvss_reason", "impact", "reproduction", "remediation"])
@pytest.mark.parametrize("blank", ["", "  \n\t "])
def test_the_texts_of_a_report_must_not_be_blank(field: str, blank: str) -> None:
    result = reports(written(), written(2, "Open admin", **{field: blank}))

    issues = check_result(result, TWO_FINDINGS, lines)

    assert places(issues) == [f"reports[1].{field}"]


def test_findings_with_no_report_are_named_in_one_issue() -> None:
    earlier = {
        "vulnerabilities": findings(
            found("A"), found("B", 6), found("C", 7), found("D", 8)
        ).to_json()
    }

    issues = check_result(reports(written(2, "B")), earlier, lines)

    assert places(issues) == ["reports"]
    assert "findings 1, 3, 4 have no report" in issues[0].message


def judgment(verdict: str = "not_applicable", line: int | None = None) -> JsonObject:
    evidence = [] if line is None else [{"file": "app.py", "line": line}]
    return {"verdict": verdict, "evidence": evidence}


def controlled(
    method: str = "GET",
    path: str = "/users/{user_id}",
    kinds: tuple[str, ...] = ("read",),
    **cells: JsonObject,
) -> JsonObject:
    controls = {name: judgment() for name in CONTROL_NAMES} | cells
    return {"method": method, "path": path, "kinds": list(kinds), "controls": controls}


def table(*entries: JsonObject) -> EndpointControls:
    return EndpointControls.model_validate({"endpoints": list(entries)})


LISTED = {"endpoints": endpoints(listed(), listed("POST", "/users", parameters=[])).to_json()}
USERS = controlled("POST", "/users", kinds=("create",), fields=judgment("present", 4))


def test_a_clean_controls_table_has_no_issues() -> None:
    result = table(controlled(login=judgment("missing", 3)), USERS)

    assert check_result(result, LISTED, lines) == []


def test_controls_with_no_earlier_endpoints_result_skip_the_list_rules() -> None:
    result = table(controlled("GET", "/anything", kinds=("create",)))

    assert check_result(result, {}, lines) == []


def test_a_repeated_controls_entry_is_an_issue_at_the_repeat() -> None:
    result = table(controlled(), controlled(), USERS)

    issues = check_result(result, LISTED, lines)

    assert places(issues) == ["endpoints[1]"]
    assert issues[0].message.startswith("GET /users/{user_id} repeats endpoints[0]")


def test_an_entry_not_in_the_endpoints_result_is_an_issue() -> None:
    result = table(controlled(), USERS, controlled("DELETE", "/users"))

    issues = check_result(result, LISTED, lines)

    assert places(issues) == ["endpoints[2]"]
    assert issues[0].message.startswith("DELETE /users is not in the endpoints result")


def test_an_entry_with_another_placeholder_name_is_matched_but_must_be_written_as_listed() -> None:
    result = table(controlled(path="/users/{id}"), USERS)

    issues = check_result(result, LISTED, lines)

    assert places(issues) == ["endpoints[0]"]
    assert "GET /users/{user_id}" in issues[0].message


def test_an_entry_written_differently_from_the_list_is_asked_to_use_the_listed_form() -> None:
    result = table(controlled("get", "/users/{user_id}?full=1"), USERS)

    issues = check_result(result, LISTED, lines)

    assert places(issues) == ["endpoints[0]"]
    assert "'get /users/{user_id}?full=1'" in issues[0].message
    assert "GET /users/{user_id}" in issues[0].message


def test_an_entry_with_no_kinds_is_an_issue() -> None:
    issues = check_result(table(controlled(kinds=()), USERS), LISTED, lines)

    assert places(issues) == ["endpoints[0].kinds"]
    assert issues[0].message.startswith("GET /users/{user_id}: ")


def test_not_applicable_with_evidence_is_an_issue() -> None:
    result = table(
        controlled(csrf={"verdict": "not_applicable", "evidence": [{"file": "app.py", "line": 3}]}),
        USERS,
    )

    issues = check_result(result, LISTED, lines)

    assert places(issues) == ["endpoints[0].controls.csrf"]
    assert issues[0].message.startswith("GET /users/{user_id}, csrf: not_applicable takes no")


@pytest.mark.parametrize("verdict", ["present", "missing"])
def test_present_and_missing_need_an_evidence_line(verdict: str) -> None:
    issues = check_result(table(controlled(role=judgment(verdict)), USERS), LISTED, lines)

    assert places(issues) == ["endpoints[0].controls.role"]
    assert issues[0].message.startswith(f"GET /users/{{user_id}}, role: {verdict} needs")


@pytest.mark.parametrize(
    ("file", "line", "text"),
    [("gone.py", 1, "'gone.py' is not a text file"), ("app.py", 21, "line 21 is past the end")],
)
def test_every_evidence_line_must_exist_and_the_issue_names_the_endpoint(
    file: str, line: int, text: str
) -> None:
    cited = {"verdict": "missing", "evidence": [{"file": file, "line": line}]}

    issues = check_result(table(controlled(output=cited), USERS), LISTED, lines)

    assert places(issues) == ["endpoints[0].controls.output.evidence[0]"]
    assert issues[0].message.startswith("GET /users/{user_id}, output: ")
    assert text in issues[0].message


MUST_JUDGE_CONTROLS = ("attempts", "enumeration", "file", "workflow", "fields")


@pytest.mark.parametrize(
    ("kinds", "control"),
    [
        (("login",), "attempts"),
        (("login",), "enumeration"),
        (("registration",), "attempts"),
        (("registration",), "enumeration"),
        (("credential_reset",), "attempts"),
        (("credential_reset",), "enumeration"),
        (("read", "upload"), "file"),
        (("payment",), "workflow"),
        (("state_change",), "workflow"),
        (("create",), "fields"),
        (("update",), "fields"),
    ],
)
def test_a_kind_must_judge_its_controls(kinds: tuple[str, ...], control: str) -> None:
    judged_all = {name: judgment("present", 3) for name in MUST_JUDGE_CONTROLS}
    entry = controlled("POST", "/users", kinds, **(judged_all | {control: judgment()}))

    issues = check_result(table(controlled(), entry), LISTED, lines)

    assert places(issues) == [f"endpoints[1].controls.{control}"]
    assert issues[0].message.startswith(f"POST /users, {control}: ")


def test_a_kind_that_judges_its_controls_has_no_issue() -> None:
    entry = controlled(
        "POST",
        "/users",
        kinds=("login", "upload", "payment"),
        attempts=judgment("missing", 3),
        enumeration=judgment("present", 3),
        file=judgment("present", 3),
        workflow=judgment("missing", 3),
    )

    assert check_result(table(controlled(), entry), LISTED, lines) == []


def test_create_without_a_request_body_need_not_judge_fields() -> None:
    bodiless = {
        "endpoints": endpoints(listed(), listed("POST", "/users", request_body=None)).to_json()
    }
    entry = controlled("POST", "/users", kinds=("create",))

    assert check_result(table(controlled(), entry), bodiless, lines) == []


def test_the_fields_rule_needs_the_endpoints_result_to_know_about_a_body() -> None:
    entry = controlled("POST", "/users", kinds=("create", "update"))

    assert check_result(table(entry), {}, lines) == []


def test_endpoints_the_table_leaves_out_are_one_issue() -> None:
    earlier = {
        "endpoints": endpoints(
            listed(),
            listed("POST", "/users"),
            listed("GET", "/a", parameters=[]),
            listed("GET", "/b", parameters=[]),
        ).to_json()
    }

    issues = check_result(table(controlled(), USERS), earlier, lines)

    assert places(issues) == ["endpoints"]
    assert "GET /a, GET /b" in issues[0].message
    assert "GET /users" not in issues[0].message


def test_an_endpoint_listed_twice_is_written_as_its_first_spelling_everywhere() -> None:
    earlier = {
        "first": endpoints(listed("GET", "/users/{id}")).to_json(),
        "second": endpoints(listed("GET", "/users/{user_id}"), listed("POST", "/users")).to_json(),
    }
    wanted = EndpointControls.wanted(earlier)
    result = table(controlled(path="/users/{id}"), USERS)

    assert wanted == ["GET /users/{id}", "POST /users"]
    assert check_result(result, earlier, lines) == []


def test_a_listed_method_with_stray_spaces_is_written_without_them() -> None:
    earlier = {
        "endpoints": endpoints(
            listed(" GET", "/users/{user_id}"), listed("POST ", "/users")
        ).to_json()
    }
    result = table(controlled(), USERS)

    assert check_result(result, earlier, lines) == []
