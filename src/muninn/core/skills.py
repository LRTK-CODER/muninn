import re
from hashlib import sha256
from pathlib import Path

from muninn.core.errors import SkillNotFoundError

BUNDLED_SKILLS = Path(__file__).resolve().parents[1] / "skills"

_SKILL_NAME = re.compile(r"[a-z][a-z0-9-]{0,63}")


def list_skills() -> list[str]:
    return sorted(entry.name for entry in BUNDLED_SKILLS.iterdir() if entry.is_dir())


def skill_path(name: str) -> Path:
    path = BUNDLED_SKILLS / name
    if not _SKILL_NAME.fullmatch(name) or not path.is_dir():
        raise SkillNotFoundError(f"no bundled skill named {name!r}; bundled: {list_skills()}")
    return path


def skill_files(folder: Path) -> list[str]:
    return sorted(
        path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()
    )


def file_digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def skill_digest(folder: Path) -> str:
    lines = [f"{name}\0{file_digest(folder / name)}\n" for name in skill_files(folder)]
    return sha256("".join(lines).encode()).hexdigest()
