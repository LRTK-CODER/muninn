from dataclasses import dataclass
from pathlib import Path

from devgates.paths import gates_home
from devgates.round_model import (
    Manifest,
    Verdict,
    manifest_from_json,
    manifest_to_json,
    verdict_from_json,
    verdict_to_json,
)


class RefusedError(Exception):
    """A command that will not go on. Its text says why and names what to call instead."""


@dataclass(frozen=True, slots=True)
class RoundPaths:
    name: str

    @property
    def directory(self) -> Path:
        return gates_home() / "rounds" / self.name

    @property
    def rule(self) -> Path:
        return self.directory / "rule.md"

    @property
    def manifest(self) -> Path:
        return self.directory / "manifest.json"

    @property
    def verdict(self) -> Path:
        return self.directory / "verdict.json"

    @property
    def read_text(self) -> Path:
        return self.directory / "read.txt"

    @property
    def slots(self) -> Path:
        return self.directory / "slots"

    @property
    def lock(self) -> Path:
        return self.directory / "start.lock"

    @property
    def ended(self) -> Path:
        return self.directory / "ended.txt"

    @property
    def result(self) -> Path:
        return self.directory / "result.md"

    @property
    def posted(self) -> Path:
        return self.directory / "posted.txt"


def write_atomically(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def load_manifest(paths: RoundPaths) -> Manifest:
    if not paths.manifest.is_file():
        raise RefusedError(
            f"No round named {paths.name!r} is frozen. "
            "Freeze its rule first: python -m devgates.round freeze <rule.md>."
        )
    return manifest_from_json(paths.manifest.read_text(encoding="utf-8"))


def save_manifest(paths: RoundPaths, manifest: Manifest) -> None:
    write_atomically(paths.manifest, manifest_to_json(manifest))


def load_verdict(paths: RoundPaths) -> Verdict | None:
    if not paths.verdict.is_file():
        return None
    return verdict_from_json(paths.verdict.read_text(encoding="utf-8"))


def save_verdict(paths: RoundPaths, verdict: Verdict) -> None:
    write_atomically(paths.verdict, verdict_to_json(verdict))


def describe_verdict(verdict: Verdict) -> str:
    lines = [f"Verdict: {verdict.result}"]
    lines += [f"- {reason}" for reason in verdict.reasons]
    lines += [f"{metric} = {value}" for metric, value in verdict.metrics.items()]
    return "\n".join(lines)
