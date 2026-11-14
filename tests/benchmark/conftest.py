import json
from pathlib import Path
from typing import Any

import pytest

from benchmark_support import BENCHMARK_DATA, FAKESHOP_ANSWERS, WriteAnswers
from benchmarks.scoring.answers import Case, load_case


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
