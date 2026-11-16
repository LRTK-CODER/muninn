import json
from pathlib import Path
from typing import Any

import pytest

from benchmark_support import FAKESHOP_VULNERABILITIES, entry
from benchmarks.scoring.answers import AnswerFormatError
from benchmarks.scoring.vulnerabilities import (
    load_vulnerability_case,
    load_vulnerability_cases,
    normalize_file,
)


@pytest.fixture
def raw() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(FAKESHOP_VULNERABILITIES.read_text())
    return loaded


def write(tmp_path: Path, raw: dict[str, Any], name: str = "app.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(raw))
    return path


def test_the_fake_answer_loads_with_its_four_kinds_of_entry() -> None:
    case = load_vulnerability_case(FAKESHOP_VULNERABILITIES)

    assert case.id == "fakeshop"
    assert case.author == "human"
    assert case.answers.repo_url is None
    by_id = {e.id: e for e in case.answers.findings}
    assert by_id["fakeshop-001"].is_vulnerable
    assert not by_id["fakeshop-trap-001"].is_vulnerable
    assert not by_id["fakeshop-ns-001"].is_scored
    assert by_id["fakeshop-002"].is_scored
    assert by_id["fakeshop-ns-001"].location.end_line is None


def test_a_model_that_wrote_the_app_is_its_author(tmp_path: Path, raw: dict[str, Any]) -> None:
    case = load_vulnerability_case(write(tmp_path, {**raw, "authorship_model": "GPT-5.5"}))

    assert case.author == "GPT-5.5"


def test_unknown_keys_are_ignored_at_every_level(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["new_top_level_key"] = {"anything": 1}
    raw["findings"][0]["new_entry_key"] = [1, 2]
    raw["findings"][0]["location"]["new_location_key"] = "x"
    raw["findings"][1]["acceptable_locations"][0]["new_place_key"] = "x"

    case = load_vulnerability_case(write(tmp_path, raw))

    assert len(case.answers.findings) == 4


@pytest.mark.parametrize("key", ["repo_id", "repo_url", "commit_sha", "findings"])
def test_a_missing_top_level_key_is_an_error(tmp_path: Path, raw: dict[str, Any], key: str) -> None:
    del raw[key]

    with pytest.raises(AnswerFormatError, match=key):
        load_vulnerability_case(write(tmp_path, raw))


@pytest.mark.parametrize("key", ["id", "is_vulnerable", "acceptable_cwes", "file"])
def test_a_missing_entry_key_is_an_error(tmp_path: Path, raw: dict[str, Any], key: str) -> None:
    del raw["findings"][0][key]

    with pytest.raises(AnswerFormatError, match=rf"findings\.0\.{key}"):
        load_vulnerability_case(write(tmp_path, raw))


def test_an_acceptable_location_needs_a_file(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["findings"][1]["acceptable_locations"] = [{"start_line": 3}]

    with pytest.raises(AnswerFormatError, match="acceptable_locations"):
        load_vulnerability_case(write(tmp_path, raw))


@pytest.mark.parametrize("value", ["maybe", "", "SCORED", None, 1])
def test_a_scoring_value_other_than_scored_or_non_scoring_is_an_error(
    tmp_path: Path, raw: dict[str, Any], value: object
) -> None:
    raw["findings"][0]["scoring"] = value

    with pytest.raises(AnswerFormatError, match=r"findings\.0\.scoring"):
        load_vulnerability_case(write(tmp_path, raw))


def test_an_entry_without_scoring_is_scored(tmp_path: Path, raw: dict[str, Any]) -> None:
    assert "scoring" not in raw["findings"][0]

    assert load_vulnerability_case(write(tmp_path, raw)).answers.findings[0].is_scored


def test_a_commit_that_is_not_forty_hex_characters_is_an_error(
    tmp_path: Path, raw: dict[str, Any]
) -> None:
    with pytest.raises(AnswerFormatError, match="commit_sha"):
        load_vulnerability_case(write(tmp_path, {**raw, "commit_sha": "abc123"}))
    assert load_vulnerability_case(write(tmp_path, {**raw, "commit_sha": "a" * 40})).answers


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("shop/routes.js", "shop/routes.js"),
        ("shop\\routes.js", "shop/routes.js"),
        ("./shop/routes.js", "shop/routes.js"),
        ("././shop/routes.js", "shop/routes.js"),
        ("/./shop/routes.js", "shop/routes.js"),
        ("./../shop/routes.js", "../shop/routes.js"),
        ("/shop/routes.js", "shop/routes.js"),
        ("//shop/routes.js", "shop/routes.js"),
        ("..\\shop\\routes.js", "../shop/routes.js"),
        ("shop/./routes.js", "shop/./routes.js"),
    ],
)
def test_paths_are_normalized_the_way_realvuln_does(given: str, expected: str) -> None:
    assert normalize_file(given) == expected
    assert normalize_file(expected) == expected


def test_file_paths_in_answers_are_normalized_when_loaded(
    tmp_path: Path, raw: dict[str, Any]
) -> None:
    raw["findings"] = [
        entry("a", "./shop\\routes.js", acceptable_locations=[{"file": "/shop/current.js"}])
    ]

    [loaded] = load_vulnerability_case(write(tmp_path, raw)).answers.findings

    assert loaded.file == "shop/routes.js"
    assert [place.file for place in loaded.places] == ["shop/routes.js", "shop/current.js"]


@pytest.mark.parametrize("text", ["{", "[]", "null"])
def test_a_file_that_is_not_a_json_object_is_an_error(tmp_path: Path, text: str) -> None:
    path = tmp_path / "app.json"
    path.write_text(text)

    with pytest.raises(AnswerFormatError, match=r"app\.json"):
        load_vulnerability_case(path)


def test_a_file_name_that_is_not_a_case_id_is_an_error(tmp_path: Path, raw: dict[str, Any]) -> None:
    with pytest.raises(AnswerFormatError, match="not a usable case id"):
        load_vulnerability_case(write(tmp_path, raw, ".hidden.json"))


def test_cases_are_read_from_the_vulnerabilities_folder_of_the_set(
    data_root: Path, tmp_path: Path, raw: dict[str, Any]
) -> None:
    folder = tmp_path / "dev" / "vulnerabilities"
    folder.mkdir(parents=True)
    write(folder, raw, "zeta.json")
    write(folder, raw, "alpha.json")
    (folder / "PROVENANCE.json").write_text('{"files": {}}')

    assert [case.id for case in load_vulnerability_cases(tmp_path, "dev")] == ["alpha", "zeta"]
    assert [case.id for case in load_vulnerability_cases(data_root, "dev")] == ["fakeshop"]


def test_a_set_without_a_vulnerabilities_folder_has_no_cases(tmp_path: Path) -> None:
    assert load_vulnerability_cases(tmp_path, "holdout") == []


def test_an_unknown_set_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(AnswerFormatError, match="unknown set 'test'"):
        load_vulnerability_cases(tmp_path, "test")


def test_one_bad_file_names_itself(tmp_path: Path, raw: dict[str, Any]) -> None:
    folder = tmp_path / "dev" / "vulnerabilities"
    folder.mkdir(parents=True)
    write(folder, raw, "good.json")
    write(folder, {**raw, "findings": "none"}, "bad.json")

    with pytest.raises(AnswerFormatError, match=r"bad\.json: findings"):
        load_vulnerability_cases(tmp_path, "dev")
