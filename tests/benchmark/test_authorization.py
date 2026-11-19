import copy
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from benchmark_support import FAKESHOP_SNAPSHOT, PINNED_HASH
from benchmarks.scoring.answers import AnswerFormatError
from benchmarks.scoring.authorization import (
    AuthorizationCase,
    Verdict,
    load_authorization_case,
    load_authorization_cases,
)
from benchmarks.scoring.sources import fetch_source, sources_dir

FAKE = Path(__file__).resolve().parents[1] / "data" / "benchmark" / "dev" / "authorization"


@pytest.fixture
def fake_case() -> AuthorizationCase:
    return load_authorization_case(FAKE / "fakeshop.json")


@pytest.fixture
def fake_raw() -> dict[str, Any]:
    raw: dict[str, Any] = json.loads((FAKE / "fakeshop.json").read_text())
    return raw


def write(tmp_path: Path, raw: dict[str, Any], name: str = "case.json") -> Path:
    path = tmp_path / "authorization" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(raw))
    return path


def test_the_fake_answer_loads_with_its_verdicts(fake_case: AuthorizationCase) -> None:
    verdicts = [endpoint.verdict for endpoint in fake_case.answers.endpoints]

    assert fake_case.id == "fakeshop"
    assert fake_case.snapshot == FAKESHOP_SNAPSHOT
    assert verdicts.count(Verdict.VULNERABLE) == 2
    assert verdicts.count(Verdict.PROTECTED) == 2


def test_cases_come_from_the_authorization_folder_of_the_set(data_root: Path) -> None:
    assert [case.id for case in load_authorization_cases(data_root, "dev")] == ["fakeshop"]


def test_a_set_without_an_authorization_folder_has_no_cases(
    data_root: Path, tmp_path: Path
) -> None:
    assert load_authorization_cases(data_root, "holdout") == []
    assert load_authorization_cases(tmp_path, "dev") == []


def test_a_holdout_case_is_read_from_the_holdout_folder(
    tmp_path: Path, fake_raw: dict[str, Any]
) -> None:
    path = tmp_path / "holdout" / "authorization" / "other.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(fake_raw))

    assert [case.id for case in load_authorization_cases(tmp_path, "holdout")] == ["other"]
    assert load_authorization_cases(tmp_path, "dev") == []


def test_an_unknown_set_is_refused(data_root: Path) -> None:
    with pytest.raises(AnswerFormatError, match="unknown set"):
        load_authorization_cases(data_root, "extra")


def test_a_file_name_that_is_not_a_case_id_is_refused(
    tmp_path: Path, fake_raw: dict[str, Any]
) -> None:
    with pytest.raises(AnswerFormatError, match="case id"):
        load_authorization_case(write(tmp_path, fake_raw, ".hidden.json"))


def mutate(raw: dict[str, Any], change: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    changed = copy.deepcopy(raw)
    change(changed)
    return changed


def file_extra(raw: dict[str, Any]) -> None:
    raw["owner"] = "someone"


def endpoint_extra(raw: dict[str, Any]) -> None:
    raw["endpoints"][0]["status"] = "authenticated"


def unknown_verdict(raw: dict[str, Any]) -> None:
    raw["endpoints"][1]["verdict"] = "mostly_fine"


def no_endpoints(raw: dict[str, Any]) -> None:
    raw["endpoints"] = []


def no_evidence(raw: dict[str, Any]) -> None:
    raw["endpoints"][2]["evidence"] = []


def evidence_with_a_kind(raw: dict[str, Any]) -> None:
    raw["endpoints"][0]["evidence"][0]["kind"] = "route"


def evidence_outside_the_service(raw: dict[str, Any]) -> None:
    raw["endpoints"][0]["evidence"][0]["file"] = "../other/routes.js"


def lower_case_method(raw: dict[str, Any]) -> None:
    raw["endpoints"][0]["method"] = "delete"


def same_endpoint_in_two_spellings(raw: dict[str, Any]) -> None:
    raw["endpoints"].append({**raw["endpoints"][0], "path": "/products/<pk>/"})


def same_endpoint_with_a_renamed_parameter_in_a_segment(raw: dict[str, Any]) -> None:
    raw["endpoints"][0]["path"] = "/reports/{year}.json"
    raw["endpoints"].append({**raw["endpoints"][0], "path": "/reports/{reportYear}.json"})


def method_the_product_does_not_accept(raw: dict[str, Any]) -> None:
    raw["endpoints"][0]["method"] = "PURGE"


def wrong_version(raw: dict[str, Any]) -> None:
    raw["format_version"] = 2


@pytest.mark.parametrize(
    ("change", "place"),
    [
        (file_extra, "owner"),
        (endpoint_extra, "endpoints.0.status"),
        (unknown_verdict, "endpoints.1.verdict"),
        (no_endpoints, "endpoints"),
        (no_evidence, "endpoints.2.evidence"),
        (evidence_with_a_kind, "endpoints.0.evidence.0.kind"),
        (evidence_outside_the_service, "endpoints.0.evidence.0"),
        (lower_case_method, "endpoints.0"),
        (same_endpoint_in_two_spellings, "file"),
        (same_endpoint_with_a_renamed_parameter_in_a_segment, "file"),
        (method_the_product_does_not_accept, "endpoints.0"),
        (wrong_version, "format_version"),
    ],
)
def test_a_file_that_breaks_the_format_is_refused_with_the_place_named(
    tmp_path: Path,
    fake_raw: dict[str, Any],
    change: Callable[[dict[str, Any]], None],
    place: str,
) -> None:
    with pytest.raises(AnswerFormatError, match=f"case.json: .*{place}"):
        load_authorization_case(write(tmp_path, mutate(fake_raw, change)))


def test_a_method_the_product_accepts_loads(tmp_path: Path, fake_raw: dict[str, Any]) -> None:
    def trace(raw: dict[str, Any]) -> None:
        raw["endpoints"][0]["method"] = "TRACE"

    case = load_authorization_case(write(tmp_path, mutate(fake_raw, trace)))

    assert case.answers.endpoints[0].method == "TRACE"


def test_the_optional_cell_may_be_left_out(tmp_path: Path, fake_raw: dict[str, Any]) -> None:
    def drop_cell(raw: dict[str, Any]) -> None:
        del raw["cell"]

    case = load_authorization_case(write(tmp_path, mutate(fake_raw, drop_cell)))

    assert case.answers.cell is None


def test_text_that_is_not_json_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "broken.json"
    path.write_text("{not json")

    with pytest.raises(AnswerFormatError, match="not valid JSON"):
        load_authorization_case(path)


def test_the_source_of_an_authorization_case_is_fetched_like_an_authentication_case(
    tmp_path: Path, fake_case: AuthorizationCase, data_root: Path
) -> None:
    home = tmp_path / "home"
    kept = sources_dir(home) / PINNED_HASH
    shutil.copytree(data_root / "sources" / "fakeshop", kept, symlinks=True)

    fetched = fetch_source(fake_case, home)

    assert (fetched.tree, fetched.content_sha256) == (kept, PINNED_HASH)
