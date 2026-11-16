import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from benchmark_support import BENCHMARK_DATA, FAKESHOP_ANSWERS, WriteAnswers
from benchmarks.scoring.answers import Case, load_case
from benchmarks.scoring.sources import FetchedSource
from demo import SCHEMAS, demo_model, write_flow, write_source
from fakes import ScriptedChatModel
from muninn.adapters.run_store import LocalRunStore
from muninn.cli import bench_scan
from muninn.core.results import RESULT_SCHEMAS


@pytest.fixture
def data_root() -> Path:
    return BENCHMARK_DATA


@pytest.fixture
def fakeshop() -> Case:
    return load_case(FAKESHOP_ANSWERS)


@pytest.fixture
def fakeshop_raw() -> dict[str, Any]:
    raw: dict[str, Any] = json.loads(FAKESHOP_ANSWERS.read_text())
    return raw


@pytest.fixture
def write_answers(tmp_path: Path) -> WriteAnswers:
    def write(raw: dict[str, Any]) -> Path:
        path = tmp_path / "answers" / "case.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(raw))
        return path

    return write


@pytest.fixture(autouse=True)
def _demo_schemas(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, schema in SCHEMAS.items():
        monkeypatch.setitem(RESULT_SCHEMAS, name, schema)


@pytest.fixture
def store(muninn_home: Path) -> LocalRunStore:
    return LocalRunStore(muninn_home)


@pytest.fixture
def flow(tmp_path: Path) -> Path:
    return write_flow(tmp_path / "flow")


@pytest.fixture
def model() -> ScriptedChatModel:
    return demo_model()


@pytest.fixture
def fetches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    tree = write_source(tmp_path / "fetched")
    fetched: list[str] = []

    def fetch_case(case: object) -> FetchedSource:
        fetched.append(getattr(case, "id", ""))
        return FetchedSource(tree, "0" * 64)

    monkeypatch.setattr("muninn.cli.bench._fetch_case", fetch_case)
    return fetched


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr(bench_scan, "sleep", slept.append)
    return slept


@pytest.fixture
def two_cases(tmp_path: Path, data_root: Path) -> Path:
    root = tmp_path / "two"
    shutil.copytree(data_root, root)
    raw = json.loads((root / "dev" / "vulnerabilities" / "fakeshop.json").read_text())
    raw["repo_id"] = "other"
    (root / "dev" / "vulnerabilities" / "other.json").write_text(json.dumps(raw))
    return root
