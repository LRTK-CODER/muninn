import json
import os
import stat
from pathlib import Path

import pytest

from muninn.adapters.api_keys import (
    KeySource,
    api_keys_path,
    find_api_key,
    remove_api_key,
    save_api_key,
)
from muninn.core.errors import LoginError

KEY = "not-a-real-key"


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_the_file_sits_next_to_the_codex_login(tmp_path: Path) -> None:
    assert api_keys_path(tmp_path) == tmp_path / "auth" / "api.json"


def test_a_saved_key_is_found_and_the_file_is_private(tmp_path: Path) -> None:
    save_api_key(tmp_path, "openai", KEY)

    found = find_api_key(tmp_path, "openai", "OPENAI_API_KEY", {})

    assert found is not None
    assert (found.value, found.source) == (KEY, KeySource.FILE)
    assert json.loads(api_keys_path(tmp_path).read_text()) == {"openai": KEY}
    assert mode(api_keys_path(tmp_path)) == 0o600


def test_the_file_is_private_from_the_moment_it_is_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[int] = []
    real_replace = os.replace

    def replace(source: str | Path, target: str | Path) -> None:
        seen.append(mode(Path(source)))
        real_replace(source, target)

    monkeypatch.setattr(os, "replace", replace)

    save_api_key(tmp_path, "anthropic", KEY)

    assert seen == [0o600]


def test_saving_one_provider_keeps_the_other(tmp_path: Path) -> None:
    save_api_key(tmp_path, "anthropic", "first")
    save_api_key(tmp_path, "openai", "second")
    save_api_key(tmp_path, "anthropic", "third")

    assert json.loads(api_keys_path(tmp_path).read_text()) == {
        "anthropic": "third",
        "openai": "second",
    }
    assert list(api_keys_path(tmp_path).parent.iterdir()) == [api_keys_path(tmp_path)]


def test_saving_tightens_a_file_that_was_too_open(tmp_path: Path) -> None:
    save_api_key(tmp_path, "openai", KEY)
    api_keys_path(tmp_path).chmod(0o644)

    save_api_key(tmp_path, "openai", "other")

    assert mode(api_keys_path(tmp_path)) == 0o600


def test_the_environment_wins_over_the_file(tmp_path: Path) -> None:
    save_api_key(tmp_path, "openai", "from-the-file")

    found = find_api_key(tmp_path, "openai", "OPENAI_API_KEY", {"OPENAI_API_KEY": KEY})

    assert found is not None
    assert (found.value, found.source) == (KEY, KeySource.ENVIRONMENT)


def test_an_empty_variable_falls_back_to_the_file(tmp_path: Path) -> None:
    save_api_key(tmp_path, "openai", KEY)

    found = find_api_key(tmp_path, "openai", "OPENAI_API_KEY", {"OPENAI_API_KEY": ""})

    assert found is not None
    assert found.source is KeySource.FILE


def test_no_key_anywhere_finds_nothing(tmp_path: Path) -> None:
    assert find_api_key(tmp_path, "openai", "OPENAI_API_KEY", {}) is None


def test_the_found_key_stays_out_of_its_text(tmp_path: Path) -> None:
    save_api_key(tmp_path, "openai", KEY)

    assert KEY not in repr(find_api_key(tmp_path, "openai", "OPENAI_API_KEY", {}))


def test_removing_a_key_keeps_the_other_and_reports_whether_one_was_there(tmp_path: Path) -> None:
    save_api_key(tmp_path, "anthropic", "first")
    save_api_key(tmp_path, "openai", "second")

    assert remove_api_key(tmp_path, "anthropic") is True
    assert remove_api_key(tmp_path, "anthropic") is False
    assert json.loads(api_keys_path(tmp_path).read_text()) == {"openai": "second"}


def test_removing_the_last_key_deletes_the_file(tmp_path: Path) -> None:
    save_api_key(tmp_path, "openai", KEY)

    assert remove_api_key(tmp_path, "openai") is True
    assert not api_keys_path(tmp_path).exists()
    assert remove_api_key(tmp_path, "openai") is False


@pytest.mark.parametrize(
    "content",
    ["{not json", "[]", '"text"', '{"openai": 5}', '{"openai": {"key": "SECRET-IN-FILE"}}'],
)
def test_a_malformed_file_is_reported_by_name_without_its_contents(
    tmp_path: Path, content: str
) -> None:
    path = api_keys_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(content)

    for action in (
        lambda: find_api_key(tmp_path, "openai", "OPENAI_API_KEY", {}),
        lambda: save_api_key(tmp_path, "openai", KEY),
        lambda: remove_api_key(tmp_path, "openai"),
    ):
        with pytest.raises(LoginError) as caught:
            action()
        assert str(path) in str(caught.value)
        assert "SECRET-IN-FILE" not in str(caught.value)
    assert path.read_text() == content


def test_a_malformed_file_does_not_matter_while_the_environment_has_the_key(
    tmp_path: Path,
) -> None:
    path = api_keys_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("{not json")

    found = find_api_key(tmp_path, "openai", "OPENAI_API_KEY", {"OPENAI_API_KEY": KEY})

    assert found is not None
    assert found.source is KeySource.ENVIRONMENT
