"""Copy authorization answer files into muninn's benchmark data.

    uv run python -m benchmarks.scoring.import_authorization --from DIR --set holdout \
        [--root benchmarks]

Run it as a person or a non-development agent. It takes every *.json file directly in DIR,
validates all of them with the loader's parsing, refuses to overwrite an existing file or to
write into a destination folder that does not already load, and copies the bytes unchanged to
<root>/<set>/authorization/<same name>. A failed run removes what it wrote. It prints counts,
hashes, and the position and field place of a problem only: never a file name, a path, an
endpoint, an evidence entry, a note, or any text from a file.
"""

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError
from pydantic_core import ErrorDetails

from benchmarks.scoring.answers import (
    ANSWER_SETS,
    CASE_ID,
    AnswerFormatError,
    CommitSnapshot,
    ContentSnapshot,
    Origin,
)
from benchmarks.scoring.authorization import (
    AuthorizationEndpoint,
    AuthorizationFile,
    Place,
    Verdict,
    authorization_dir,
    load_authorization_case,
    load_authorization_cases,
    parse_authorization,
)

FORMAT_NAMES = frozenset(
    name
    for model in (
        AuthorizationFile,
        AuthorizationEndpoint,
        Place,
        Origin,
        CommitSnapshot,
        ContentSnapshot,
    )
    for name in model.model_fields
) | {"commit", "content-sha256"}
ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth")


class ImportFailedError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Source:
    name: str
    content: bytes
    answers: AuthorizationFile


def _ordinal(position: int) -> str:
    return ORDINALS[position - 1] if position <= len(ORDINALS) else f"#{position}"


def _describe(problem: ErrorDetails) -> str:
    location = tuple(problem["loc"])
    unexpected = problem["type"] == "extra_forbidden"
    if unexpected:
        location = location[:-1]
    place = ".".join(
        str(part) if isinstance(part, int) or part in FORMAT_NAMES else "?" for part in location
    )
    return f"{place or 'file'}: {'unexpected key' if unexpected else problem['type']}"


def _safe_problems(text: str) -> str:
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        return "not valid JSON"
    try:
        AuthorizationFile.model_validate(raw)
    except ValidationError as error:
        return "; ".join(_describe(problem) for problem in error.errors())
    return "does not load"


def read_sources(source_dir: Path) -> list[Source]:
    paths = sorted(path for path in source_dir.glob("*.json") if path.is_file())
    if not paths:
        raise ImportFailedError("the source folder has no *.json file")
    sources: list[Source] = []
    for position, path in enumerate(paths, 1):
        label = f"the {_ordinal(position)} file"
        if not CASE_ID.fullmatch(path.stem):
            raise ImportFailedError(f"{label}: the file name is not a usable case id")
        try:
            content = path.read_bytes()
            text = content.decode("utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise ImportFailedError(f"{label}: cannot be read as UTF-8 text") from error
        try:
            answers = parse_authorization(text)
        except AnswerFormatError as error:
            raise ImportFailedError(f"{label}: {_safe_problems(text)}") from error
        sources.append(Source(path.name, content, answers))
    return sources


def write_exclusive(destination: Path, sources: Sequence[Source]) -> None:
    created: list[Path] = []
    try:
        for source in sources:
            path = destination / source.name
            with path.open("xb") as handle:
                created.append(path)
                handle.write(source.content)
    except OSError as error:
        for path in created:
            path.unlink(missing_ok=True)
        raise ImportFailedError(
            f"writing a file failed ({type(error).__name__}); nothing was written"
        ) from error


def _check_destination(destination: Path, sources: Sequence[Source]) -> None:
    try:
        taken = sum(1 for source in sources if os.path.lexists(destination / source.name))
        existing = sorted(destination.glob("*.json"))
    except OSError as error:
        raise ImportFailedError(
            f"checking the destination failed ({type(error).__name__}); nothing was written"
        ) from error
    if taken:
        raise ImportFailedError(f"{taken} destination file(s) already exist; nothing was written")
    try:
        for path in existing:
            load_authorization_case(path)
    except AnswerFormatError as error:
        raise ImportFailedError(
            f"the destination folder holds {len(existing)} file(s) and does not load;"
            " nothing was written"
        ) from error


def import_authorization(source_dir: Path, data_root: Path, answer_set: str) -> list[Source]:
    if answer_set not in ANSWER_SETS:
        raise ImportFailedError(f"unknown set; use one of {', '.join(ANSWER_SETS)}")
    sources = read_sources(source_dir)
    destination = authorization_dir(data_root, answer_set)
    _check_destination(destination, sources)
    try:
        destination.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise ImportFailedError(
            f"creating the destination folder failed ({type(error).__name__}); nothing was written"
        ) from error
    write_exclusive(destination, sources)
    return sources


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="import_authorization", description=__doc__.split("\n")[0]
    )
    parser.add_argument("--from", dest="source", type=Path, required=True, metavar="DIR")
    parser.add_argument("--set", dest="answer_set", required=True, choices=ANSWER_SETS)
    parser.add_argument("--root", type=Path, default=Path("benchmarks"))
    options = parser.parse_args(argv)
    try:
        sources = import_authorization(options.source, options.root, options.answer_set)
        loaded = load_authorization_cases(options.root, options.answer_set)
    except (ImportFailedError, AnswerFormatError) as error:
        message = str(error) if isinstance(error, ImportFailedError) else "the folder does not load"
        sys.stderr.write(f"error: {message}\n")
        return 1
    endpoints = [endpoint for source in sources for endpoint in source.answers.endpoints]
    vulnerable = sum(1 for endpoint in endpoints if endpoint.verdict is Verdict.VULNERABLE)
    sys.stdout.write(f"Wrote {len(sources)} file(s), {len(endpoints)} endpoint(s): ")
    sys.stdout.write(f"{vulnerable} vulnerable, {len(endpoints) - vulnerable} protected\n")
    for source in sources:
        sys.stdout.write(f"sha256 {hashlib.sha256(source.content).hexdigest()}\n")
    sys.stdout.write(
        f"load_authorization_cases({options.answer_set}) now returns {len(loaded)} case(s)\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
