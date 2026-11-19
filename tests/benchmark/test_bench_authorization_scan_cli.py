import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from benchmark_support import BENCHMARK_DATA, FAKESHOP_AUTHORIZATION
from benchmarks.scoring.answers import Case
from benchmarks.scoring.authorization import AuthorizationCase
from benchmarks.scoring.sources import FetchedSource
from benchmarks.scoring.vulnerabilities import VulnerabilityCase
from fakes import ScriptedChatModel, provider_for
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core.models import RunStatus

runner = CliRunner()


def scan(data_root: Path, flow: Path, model: ScriptedChatModel, *arguments: str) -> Result:
    options = ["--set", "dev", "--flow", str(flow), "--data-root", str(data_root)]
    return runner.invoke(
        app,
        ["bench", "scan", *arguments, *options],
        obj={"model_provider": provider_for(model)},
        env={"COLUMNS": "200"},
    )


@pytest.fixture
def authorization_only(tmp_path: Path) -> Path:
    folder = tmp_path / "data" / "dev" / "authorization"
    folder.mkdir(parents=True)
    shutil.copy(FAKESHOP_AUTHORIZATION, folder / "shopfront.json")
    return tmp_path / "data"


def test_a_case_with_only_authorization_answers_is_fetched_and_scanned(
    store: LocalRunStore,
    authorization_only: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    result = scan(authorization_only, flow, model)

    assert result.exit_code == 0, result.output
    assert fetches == ["shopfront"]
    [project] = store.list_projects()
    [run] = store.list_runs("shopfront")
    assert project.name == "shopfront"
    assert run.status is RunStatus.SUCCEEDED


def test_a_case_id_with_answers_of_several_kinds_is_one_project_scanned_once(
    store: LocalRunStore,
    data_root: Path,
    tmp_path: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    root = tmp_path / "wider"
    shutil.copytree(data_root, root)
    shutil.copy(FAKESHOP_AUTHORIZATION, root / "dev" / "authorization" / "shopfront.json")

    result = scan(root, flow, model)

    assert result.exit_code == 0, result.output
    assert fetches == ["fakeshop", "shopfront"]
    assert sorted(project.name for project in store.list_projects()) == ["fakeshop", "shopfront"]
    assert len(store.list_runs("fakeshop")) == 1


def test_an_authorization_case_can_be_chosen_by_its_id(
    store: LocalRunStore,
    authorization_only: Path,
    flow: Path,
    model: ScriptedChatModel,
    fetches: list[str],
) -> None:
    assert scan(authorization_only, flow, model, "nothere").exit_code == 1

    result = scan(authorization_only, flow, model, "shopfront")

    assert result.exit_code == 0, result.output
    assert fetches == ["shopfront"]


FIRST_COMMIT = "1" * 40
SECOND_COMMIT = "2" * 40


def write_answer(path: Path, answer: str, commit: str) -> None:
    raw = json.loads((BENCHMARK_DATA / "dev" / answer / "fakeshop.json").read_text())
    if answer == "vulnerabilities":
        raw = {**raw, "repo_id": path.stem, "commit_sha": commit}
    else:
        raw = {
            **raw,
            "origin": {**raw["origin"], "commit": commit},
            "snapshot": {"kind": "commit", "value": commit},
        }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(raw))


@pytest.fixture
def fetched_cases(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[object]:
    tree = tmp_path / "tree"
    tree.mkdir()
    fetched: list[object] = []

    def fetch_case(case: object) -> FetchedSource:
        fetched.append(case)
        return FetchedSource(tree, "0" * 64)

    monkeypatch.setattr("muninn.cli.bench._fetch_case", fetch_case)
    return fetched


def fetch(root: Path) -> Result:
    return runner.invoke(app, ["bench", "fetch", "--data-root", str(root)])


def test_a_vulnerability_answer_keeps_the_source_of_its_case_when_authorization_pins_another(
    tmp_path: Path, fetched_cases: list[object]
) -> None:
    write_answer(tmp_path / "dev/vulnerabilities/shop.json", "vulnerabilities", FIRST_COMMIT)
    write_answer(tmp_path / "dev/authorization/shop.json", "authorization", SECOND_COMMIT)

    result = fetch(tmp_path)

    assert result.exit_code == 0, result.output
    [fetched] = fetched_cases
    assert isinstance(fetched, VulnerabilityCase)
    assert fetched.answers.commit_sha == FIRST_COMMIT


def test_an_authentication_answer_keeps_the_source_of_its_case_when_authorization_pins_another(
    tmp_path: Path, fetched_cases: list[object]
) -> None:
    write_answer(tmp_path / "dev/answers/shop.json", "answers", FIRST_COMMIT)
    write_answer(tmp_path / "dev/vulnerabilities/shop.json", "vulnerabilities", SECOND_COMMIT)
    write_answer(tmp_path / "dev/authorization/shop.json", "authorization", SECOND_COMMIT)

    result = fetch(tmp_path)

    assert result.exit_code == 0, result.output
    [fetched] = fetched_cases
    assert isinstance(fetched, Case)
    assert fetched.answers.origin.commit == FIRST_COMMIT


def test_an_authorization_only_case_is_fetched_from_its_own_pin(
    tmp_path: Path, fetched_cases: list[object]
) -> None:
    write_answer(tmp_path / "dev/authorization/shop.json", "authorization", SECOND_COMMIT)

    result = fetch(tmp_path)

    assert result.exit_code == 0, result.output
    [fetched] = fetched_cases
    assert isinstance(fetched, AuthorizationCase)
    assert fetched.answers.origin.commit == SECOND_COMMIT
