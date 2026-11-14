import copy
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from benchmark_support import FAKESHOP_SNAPSHOT, WriteAnswers
from benchmarks.scoring.answers import (
    AnswerFormatError,
    AnswerStatus,
    Case,
    load_case,
    load_cases,
)


def test_the_fake_answer_loads_as_a_case_named_after_its_file(fakeshop: Case) -> None:
    assert fakeshop.id == "fakeshop"
    assert fakeshop.answers.project == "fakeshop"
    assert len(fakeshop.answers.endpoints) == 7
    assert fakeshop.snapshot == FAKESHOP_SNAPSHOT


def test_every_status_maps_to_muninns_access_or_is_left_out() -> None:
    assert {status.value: status.access for status in AnswerStatus} == {
        "authenticated": "authenticated",
        "explicit_public": "public",
        "no_check_found": "public",
        "unknown": "unknown",
        "undecided": None,
    }


def test_cases_come_from_the_set_folder(data_root: Path) -> None:
    assert [case.id for case in load_cases(data_root, "dev")] == ["fakeshop"]
    assert load_cases(data_root, "holdout") == []


def test_an_unknown_set_is_refused(data_root: Path) -> None:
    with pytest.raises(AnswerFormatError, match="unknown set"):
        load_cases(data_root, "extra")


def mutate(raw: dict[str, Any], change: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    changed = copy.deepcopy(raw)
    change(changed)
    return changed


def drop_cell(raw: dict[str, Any]) -> None:
    del raw["cell"]


def top_level_extra(raw: dict[str, Any]) -> None:
    raw["owner"] = "someone"


def endpoint_extra(raw: dict[str, Any]) -> None:
    raw["endpoints"][0]["excerpt"] = "source text"


def wrong_version(raw: dict[str, Any]) -> None:
    raw["format_version"] = 2


def unknown_status(raw: dict[str, Any]) -> None:
    raw["endpoints"][0]["status"] = "mostly_fine"


def lower_case_method(raw: dict[str, Any]) -> None:
    raw["endpoints"][0]["method"] = "get"


def no_evidence(raw: dict[str, Any]) -> None:
    raw["endpoints"][0]["evidence"] = []


def evidence_outside_the_service(raw: dict[str, Any]) -> None:
    raw["endpoints"][0]["evidence"][0]["file"] = "../other/routes.js"


def undecided_but_confirmed(raw: dict[str, Any]) -> None:
    raw["endpoints"][-1]["is_confirmed"] = True


def short_hash(raw: dict[str, Any]) -> None:
    raw["snapshot"]["value"] = "abc123"


def commit_kind_with_a_content_hash(raw: dict[str, Any]) -> None:
    raw["snapshot"]["kind"] = "commit"


def same_endpoint_in_two_spellings(raw: dict[str, Any]) -> None:
    raw["endpoints"][2]["path"] = "/products/:id"
    raw["endpoints"].append({**raw["endpoints"][2], "path": "/products/<int:pk>/"})


def no_endpoints(raw: dict[str, Any]) -> None:
    raw["endpoints"] = []


def weak_auth_with_a_stray_key(raw: dict[str, Any]) -> None:
    raw["endpoints"][0]["weak_auth"] = {"file": "a.js", "line": 1, "is_confirmed": True, "x": 1}


@pytest.mark.parametrize(
    "change",
    [
        top_level_extra,
        endpoint_extra,
        wrong_version,
        unknown_status,
        lower_case_method,
        no_evidence,
        evidence_outside_the_service,
        undecided_but_confirmed,
        short_hash,
        commit_kind_with_a_content_hash,
        same_endpoint_in_two_spellings,
        no_endpoints,
        weak_auth_with_a_stray_key,
    ],
)
def test_a_file_that_breaks_the_format_is_refused(
    fakeshop_raw: dict[str, Any],
    write_answers: WriteAnswers,
    change: Callable[[dict[str, Any]], None],
) -> None:
    with pytest.raises(AnswerFormatError):
        load_case(write_answers(mutate(fakeshop_raw, change)))


def test_the_optional_cell_may_be_left_out(
    fakeshop_raw: dict[str, Any], write_answers: WriteAnswers
) -> None:
    assert load_case(write_answers(mutate(fakeshop_raw, drop_cell))).answers.cell is None


def test_an_error_names_where_the_problem_is_without_repeating_the_values(
    fakeshop_raw: dict[str, Any], write_answers: WriteAnswers
) -> None:
    def label(raw: dict[str, Any]) -> None:
        raw["endpoints"][1]["status"] = "private-label-xyz"
        raw["endpoints"][1]["path"] = "/private-path-xyz"
        raw["endpoints"][2]["labeled_by"] = None

    with pytest.raises(AnswerFormatError) as caught:
        load_case(write_answers(mutate(fakeshop_raw, label)))

    message = str(caught.value)
    assert "endpoints.1.status" in message
    assert "endpoints.2.labeled_by" in message
    assert "private" not in message


def test_text_that_is_not_json_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "broken.json"
    path.write_text("{not json")

    with pytest.raises(AnswerFormatError, match="not valid JSON"):
        load_case(path)
