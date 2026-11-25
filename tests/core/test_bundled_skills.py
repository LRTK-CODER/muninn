import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from muninn.core.errors import SkillNotFoundError
from muninn.core.skills import (
    BUNDLED_SKILLS,
    file_digest,
    list_skills,
    skill_digest,
    skill_files,
    skill_path,
)

SKILL = "security-audit"
UPSTREAM_COMMIT = "c1c8a8c1471069fb0e188eeaff69b8e8db6564a8"


def manifest() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(
        (BUNDLED_SKILLS / f"{SKILL}.manifest.json").read_text(encoding="utf-8")
    )
    return loaded


def manifest_paths() -> list[str]:
    return [entry["path"] for entry in manifest()["files"]]


def manifest_files() -> dict[str, str]:
    return {entry["path"]: entry["sha256"] for entry in manifest()["files"]}


def test_the_security_audit_skill_is_bundled() -> None:
    assert list_skills() == [SKILL]
    assert skill_path(SKILL) == BUNDLED_SKILLS / SKILL
    assert (skill_path(SKILL) / "SKILL.md").is_file()


@pytest.mark.parametrize("name", ["missing", "../skills", "", "security-audit/.."])
def test_an_unknown_skill_name_is_refused(name: str) -> None:
    with pytest.raises(SkillNotFoundError):
        skill_path(name)


def test_every_bundled_file_has_the_hash_the_manifest_pins() -> None:
    folder = skill_path(SKILL)

    actual = {name: file_digest(folder / name) for name in skill_files(folder)}

    assert actual == manifest_files()


def test_the_manifest_lists_exactly_the_files_that_are_present() -> None:
    folder = skill_path(SKILL)

    assert skill_files(folder) == sorted(manifest_paths())
    assert not any(name.startswith("/") or ".." in name for name in manifest_paths())


def test_the_manifest_names_the_upstream_repository_and_commit() -> None:
    assert manifest()["repository"] == "https://github.com/cloudflare/security-audit-skill"
    assert manifest()["commit"] == UPSTREAM_COMMIT


def test_the_upstream_license_is_beside_the_folder_not_inside_it() -> None:
    license_text = (BUNDLED_SKILLS / f"{SKILL}.LICENSE").read_text(encoding="utf-8")

    assert license_text.startswith("MIT License")
    assert "Cloudflare, Inc." in license_text
    assert not any("LICENSE" in name for name in manifest_files())


def test_the_digest_is_stable() -> None:
    folder = skill_path(SKILL)

    assert skill_digest(folder) == skill_digest(folder)
    assert len(skill_digest(folder)) == 64


def test_the_digest_changes_when_one_byte_of_a_file_changes(tmp_path: Path) -> None:
    copy = tmp_path / SKILL
    shutil.copytree(skill_path(SKILL), copy)
    assert skill_digest(copy) == skill_digest(skill_path(SKILL))

    target = copy / "SKILL.md"
    content = target.read_bytes()
    target.write_bytes(bytes([content[0] ^ 1]) + content[1:])

    assert skill_digest(copy) != skill_digest(skill_path(SKILL))


def test_the_digest_changes_when_a_file_is_added_or_renamed(tmp_path: Path) -> None:
    copy = tmp_path / SKILL
    shutil.copytree(skill_path(SKILL), copy)
    original = skill_digest(copy)

    (copy / "EXTRA.md").write_text("x", encoding="utf-8")
    assert skill_digest(copy) != original

    (copy / "EXTRA.md").unlink()
    (copy / "HUNTING.md").rename(copy / "HUNTING-RENAMED.md")
    assert skill_digest(copy) != original
