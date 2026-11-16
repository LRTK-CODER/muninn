"""Copy RealVuln ground-truth files into muninn's benchmark data.

    uv run python -m benchmarks.scoring.import_realvuln <RealVuln checkout> <benchmarks folder> \
        --group vampi|dev|holdout

Run it as a person or a non-development agent. The groups are:

- vampi: `ground-truth/realvuln-vampi/ground-truth.json` becomes the dev case `vampi`.
- dev: eight generated Python apps, the k-th Django app and the k-th FastAPI app of model k, where
  the models are ordered Claude Opus 4.7, GPT-5.5, GPT-5.5 x-high, Kimi K2.6 and apps are ordered
  by repo id. The case id is the repo id.
- holdout: every other generated Python app, ordered by repo id, as the cases h01, h02, ...

It validates every chosen file, copies the bytes unchanged to
<benchmarks folder>/<set>/vulnerabilities/<case>.json, checks each copy's sha256 against the
source, and merges the RealVuln commit, the hashes, and the entry counts into PROVENANCE.json in
that folder. It prints counts only, never an app name of the holdout set or an entry.
"""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from benchmarks.scoring.answers import AnswerFormatError
from benchmarks.scoring.vulnerabilities import (
    PROVENANCE,
    VulnerabilityAnswers,
    parse_vulnerability_answers,
    vulnerabilities_dir,
)

MANIFEST = "benchmark-manifest.json"
MODELS = ("Claude Opus 4.7", "GPT-5.5", "GPT-5.5 x-high", "Kimi K2.6")
FRAMEWORKS = ("django", "fastapi")
VAMPI_REPO = "realvuln-vampi"
VAMPI_CASE = "vampi"
GROUPS = ("vampi", "dev", "holdout")

type Group = Literal["vampi", "dev", "holdout"]


class ImportFailedError(Exception):
    pass


class _Repo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    language: str
    framework: str | None = None
    authorship: str
    authorship_model: str | None = None


class _Manifest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    repos: dict[str, _Repo]


@dataclass(frozen=True, slots=True)
class Planned:
    case: str
    repo_id: str


@dataclass(frozen=True, slots=True)
class ImportedFile:
    case: str
    sha256: str
    vulnerable: int
    safe: int
    non_scoring: int


def answer_set_of(group: Group) -> str:
    return "holdout" if group == "holdout" else "dev"


def plan_group(checkout: Path, group: Group) -> list[Planned]:
    if group == "vampi":
        return [Planned(VAMPI_CASE, VAMPI_REPO)]
    manifest = _read_manifest(checkout)
    generated = {
        repo_id: repo
        for repo_id, repo in manifest.repos.items()
        if repo.language == "python" and repo.authorship == "llm_generated"
    }
    dev = _dev_repo_ids(generated)
    if group == "dev":
        return [Planned(repo_id, repo_id) for repo_id in dev]
    rest = sorted(repo_id for repo_id in generated if repo_id not in dev)
    return [Planned(f"h{number:02d}", repo_id) for number, repo_id in enumerate(rest, 1)]


def _read_manifest(checkout: Path) -> _Manifest:
    path = checkout / MANIFEST
    try:
        return _Manifest.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValidationError) as error:
        raise ImportFailedError(f"cannot read {MANIFEST}: {error}") from error


def _dev_repo_ids(generated: dict[str, _Repo]) -> list[str]:
    chosen: list[str] = []
    for number, model in enumerate(MODELS, 1):
        for framework in FRAMEWORKS:
            apps = sorted(
                repo_id
                for repo_id, repo in generated.items()
                if repo.authorship_model == model and repo.framework == framework
            )
            if len(apps) < number:
                raise ImportFailedError(
                    f"model {number} ({model}) has {len(apps)} {framework} app(s), "
                    f"and the split needs {number}"
                )
            chosen.append(apps[number - 1])
    return chosen


def import_group(checkout: Path, data_root: Path, group: Group) -> list[ImportedFile]:
    checkout = checkout.resolve()
    plan = plan_group(checkout, group)
    if not plan:
        raise ImportFailedError(f"the {group} group has no apps")
    sources = {item.case: _answer_path(checkout, item) for item in plan}
    commit = _committed_commit(checkout, list(sources.values()))
    contents = {case: path.read_bytes() for case, path in sources.items()}
    summaries = {case: _summarize(case, content) for case, content in contents.items()}
    answer_set = answer_set_of(group)
    destination = vulnerabilities_dir(data_root, answer_set)
    _require_one_commit(data_root, commit)
    for case, content in contents.items():
        existing = destination / f"{case}.json"
        if existing.exists() and existing.read_bytes() != content:
            raise ImportFailedError(f"{case}: a different file is already imported")
    destination.mkdir(parents=True, exist_ok=True)
    for case, summary in summaries.items():
        copy = destination / f"{case}.json"
        copy.write_bytes(contents[case])
        if hashlib.sha256(copy.read_bytes()).hexdigest() != summary.sha256:
            raise ImportFailedError(f"{case}: the copy differs from the source")
    _write_provenance(destination / PROVENANCE, commit, list(summaries.values()))
    return list(summaries.values())


def _answer_path(checkout: Path, item: Planned) -> Path:
    path = checkout / "ground-truth" / item.repo_id / "ground-truth.json"
    if not path.is_file():
        raise ImportFailedError(f"{item.case}: no ground-truth file in the checkout")
    return path


def _summarize(case: str, content: bytes) -> ImportedFile:
    try:
        answers = parse_vulnerability_answers(content.decode("utf-8"))
    except (AnswerFormatError, UnicodeDecodeError) as error:
        raise ImportFailedError(f"{case}: does not follow the answer format: {error}") from error
    return ImportedFile(case, hashlib.sha256(content).hexdigest(), *_entry_counts(answers))


def _entry_counts(answers: VulnerabilityAnswers) -> tuple[int, int, int]:
    scored = [entry for entry in answers.findings if entry.is_scored]
    vulnerable = sum(1 for entry in scored if entry.is_vulnerable)
    return vulnerable, len(scored) - vulnerable, len(answers.findings) - len(scored)


def _committed_commit(checkout: Path, files: list[Path]) -> str:
    try:
        commit = _git(checkout, "rev-parse", "HEAD")
        dirty = _git(checkout, "status", "--porcelain", "--", *(str(f) for f in files))
    except (subprocess.CalledProcessError, FileNotFoundError) as error:
        raise ImportFailedError("the checkout is not a git repository") from error
    if dirty:
        raise ImportFailedError("a chosen file has uncommitted changes, so no commit describes it")
    return commit


def _git(directory: Path, *arguments: str) -> str:
    git = shutil.which("git")
    if git is None:
        raise FileNotFoundError("git")
    done = subprocess.run(  # noqa: S603
        [git, "-C", str(directory), *arguments], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def _require_one_commit(data_root: Path, commit: str) -> None:
    """The dev and holdout split depends on the RealVuln revision, so imports share one."""
    for answer_set in ("dev", "holdout"):
        path = vulnerabilities_dir(data_root, answer_set) / PROVENANCE
        if not path.exists():
            continue
        recorded = json.loads(path.read_text(encoding="utf-8"))["files"].values()
        others = {item["realvuln_commit"] for item in recorded} - {commit}
        if others:
            raise ImportFailedError(
                f"the {answer_set} set was imported from RealVuln {', '.join(sorted(others))}; "
                f"import every group from that commit, not {commit}"
            )


def _write_provenance(path: Path, commit: str, files: list[ImportedFile]) -> None:
    recorded = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"files": {}}
    for item in files:
        recorded["files"][f"{item.case}.json"] = {
            "realvuln_commit": commit,
            "sha256": item.sha256,
            "entries": {
                "vulnerable": item.vulnerable,
                "safe": item.safe,
                "non_scoring": item.non_scoring,
            },
        }
    recorded["files"] = dict(sorted(recorded["files"].items()))
    path.write_text(json.dumps(recorded, indent=2) + "\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="import_realvuln", description=__doc__.split("\n")[0])
    parser.add_argument("checkout", type=Path, help="a RealVuln checkout")
    parser.add_argument("data_root", type=Path, help="muninn benchmarks folder")
    parser.add_argument("--group", required=True, choices=GROUPS)
    options = parser.parse_args(argv)
    group: Group = options.group
    try:
        imported = import_group(options.checkout, options.data_root, group)
    except ImportFailedError as error:
        sys.stderr.write(f"error: {error}\n")
        return 1
    if group != "holdout":
        for item in imported:
            sys.stdout.write(
                f"{item.case}: {item.vulnerable} vulnerable, {item.safe} safe, "
                f"{item.non_scoring} non-scoring\n"
            )
    sys.stdout.write(
        f"Imported {len(imported)} file(s) into "
        f"{vulnerabilities_dir(options.data_root, answer_set_of(group))}: "
        f"{sum(item.vulnerable for item in imported)} vulnerable, "
        f"{sum(item.safe for item in imported)} safe, "
        f"{sum(item.non_scoring for item in imported)} non-scoring entries\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
