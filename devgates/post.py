import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from devgates.gh import GhError, gh
from devgates.numbers import Measured, Origin, trace

USAGE = "usage: python -m devgates.post [--source <file>]... -- <gh arguments>"
BODY_FILE_HINT = (
    "Write the body to a file and give it to gh with --body-file <file>; the check reads that file."
)


@dataclass(frozen=True, slots=True)
class _Command:
    """The short flags of a gh command as `gh <noun> <verb> --help` lists them: the ones that take
    a value and the ones that do not."""

    values: str
    switches: str


COMMANDS = {
    ("issue", "create"): _Command("abFlmpRTt", "e"),
    ("issue", "comment"): _Command("bFR", "ew"),
    ("issue", "edit"): _Command("bFmRt", ""),
    ("pr", "create"): _Command("aBbFHlmpRrTt", "defw"),
    ("pr", "comment"): _Command("bFR", "ew"),
    ("pr", "edit"): _Command("BbFmRt", ""),
    ("pr", "review"): _Command("bFR", "acr"),
}

LONG_VALUES = frozenset(
    {
        "assignee",
        "base",
        "blocked-by",
        "blocking",
        "body",
        "body-file",
        "head",
        "label",
        "milestone",
        "parent",
        "project",
        "recover",
        "reviewer",
        "repo",
        "template",
        "title",
        "type",
    }
    | {
        f"{prefix}-{name}"
        for prefix in ("add", "remove")
        for name in (
            "assignee",
            "blocked-by",
            "blocking",
            "label",
            "project",
            "reviewer",
            "sub-issue",
        )
    }
)

EDITS = frozenset({("issue", "edit"), ("pr", "edit")})


class PostRefusedError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Finding:
    """A measured number of a posted text, where it stands, and where a source holds it."""

    document: str
    number: Measured
    line: int
    line_text: str
    origin: Origin | None


class UnsourcedNumbersError(PostRefusedError):
    def __init__(self, unsourced: list[Finding], *, sources_given: bool) -> None:
        self.unsourced = unsourced
        super().__init__(_refusal(unsourced, sources_given=sources_given))


@dataclass(frozen=True, slots=True)
class Checked:
    findings: list[Finding]


@dataclass(frozen=True, slots=True)
class _Documents:
    body: Path | None
    title: str | None


def _refusal(unsourced: list[Finding], *, sources_given: bool) -> str:
    plural = "s are" if len(unsourced) != 1 else " is"
    lines = [
        f"refused: {len(unsourced)} measured number{plural} in none of the sources"
        + ("" if sources_given else " (no --source was given)")
    ]
    lines.extend(
        f"  {found.document}:{found.line}  {found.number.text}  ({found.number.kind})"
        f"  {found.line_text.strip()}"
        for found in unsourced
    )
    documents = sorted({found.document for found in unsourced})
    lines.append(
        "Name the file that holds each number with --source <file>, "
        f"or take the number out of {' and '.join(documents)}."
    )
    return "\n".join(lines)


def _flags(arguments: Sequence[str]) -> Iterator[tuple[str, str | None]]:
    """Each flag of a posting command as gh reads it, with its value when it takes one. A short
    flag that is not alone, such as the cluster -cF, is refused because gh may read it in more than
    one way."""
    command = COMMANDS[(arguments[0], arguments[1])]
    remaining = iter(arguments[2:])
    for argument in remaining:
        if argument.startswith("--") and len(argument) > 2:
            name, equals, attached = argument.partition("=")
            if equals:
                yield name, attached
            else:
                yield name, next(remaining, None) if name[2:] in LONG_VALUES else None
        elif argument.startswith("-") and len(argument) > 1:
            letter, rest = argument[1], argument[2:]
            if letter in command.values:
                if not rest:
                    yield f"-{letter}", next(remaining, None)
                else:
                    yield f"-{letter}", rest[1:] if rest.startswith("=") else rest
            elif letter in command.switches and not rest:
                yield f"-{letter}", None
            else:
                raise PostRefusedError(
                    f"refused: the gate cannot read the short flags {argument} for sure. "
                    f"{BODY_FILE_HINT}"
                )


UNREADABLE_FLAGS = frozenset(
    {
        "--body",
        "-b",
        "--fill",
        "-f",
        "--editor",
        "-e",
        "--web",
        "-w",
        "--template",
        "-T",
        "--recover",
    }
)


def _refuse_text_the_check_cannot_read(flag: str) -> PostRefusedError:
    return PostRefusedError(
        f"refused: {flag} gives the title or the body on the command line, from the commits, "
        f"from an editor or from a template, and the check can only read a file. {BODY_FILE_HINT}"
    )


def _require_posting(arguments: Sequence[str]) -> None:
    if tuple(arguments[:2]) not in COMMANDS:
        shown = " ".join(arguments[:2]) or "(nothing)"
        raise PostRefusedError(
            f"refused: gh {shown} is not one of the commands that post a text "
            f"({', '.join(' '.join(command) for command in sorted(COMMANDS))}). "
            "A merge goes through python -m devgates.merge."
        )


def _one_body_file(bodies: list[str]) -> Path:
    if not bodies:
        raise PostRefusedError(f"refused: the gh arguments give no body file. {BODY_FILE_HINT}")
    if len(bodies) > 1:
        raise PostRefusedError(
            f"refused: the gh arguments give {len(bodies)} body files. Give one with "
            "--body-file <file>."
        )
    if bodies[0] == "-":
        raise PostRefusedError(
            f"refused: a body read from the standard input cannot be checked. {BODY_FILE_HINT}"
        )
    return Path(bodies[0])


def _documents(arguments: Sequence[str]) -> _Documents:
    _require_posting(arguments)
    bodies: list[str] = []
    title: str | None = None
    for flag, value in _flags(arguments):
        if flag in UNREADABLE_FLAGS or flag.startswith("--fill"):
            raise _refuse_text_the_check_cannot_read(flag)
        if flag in ("--body-file", "-F", "--title", "-t"):
            if value is None:
                raise PostRefusedError(f"refused: {flag} has no value. {BODY_FILE_HINT}")
            if flag in ("--body-file", "-F"):
                bodies.append(value)
            else:
                title = value
    if not bodies and title is not None and tuple(arguments[:2]) in EDITS:
        return _Documents(None, title)
    return _Documents(_one_body_file(bodies), title)


def _read(path: Path, what: str) -> str:
    if not path.is_file():
        raise PostRefusedError(f"refused: {what} {path} does not exist or is not a file")
    return path.read_text(encoding="utf-8", errors="replace")


def check(
    gh_arguments: Sequence[str],
    sources: Sequence[Path],
    declared: Mapping[str, str] | None = None,
) -> Checked:
    """Read the body the gh arguments name and the sources, and raise UnsourcedNumbersError when a
    measured number of the body or the title is in none of the sources. `declared` maps a name to a
    text that counts as a source without being a file, such as the rule a round declares."""
    documents = _documents(gh_arguments)
    held: dict[str, str] = {}
    texts: list[tuple[str, str]] = []
    if documents.body is not None:
        texts.append((str(documents.body), _read(documents.body, "the body file")))
    for source in sources:
        if (
            documents.body is not None
            and source.is_file()
            and source.resolve() == documents.body.resolve()
        ):
            raise PostRefusedError(
                f"refused: the source {source} is the body file itself, which holds every "
                "number of itself. Name the file the numbers come from."
            )
        held[str(source)] = _read(source, "the source file")
    held.update(declared or {})
    if documents.title is not None:
        texts.append(("--title", documents.title))
    findings = [
        Finding(label, item.number, item.line, text.splitlines()[item.line - 1], item.origin)
        for label, text in texts
        for item in trace(text, held)
    ]
    unsourced = [found for found in findings if found.origin is None]
    if unsourced:
        raise UnsourcedNumbersError(unsourced, sources_given=bool(held))
    return Checked(findings)


def post(
    gh_arguments: Sequence[str],
    sources: Sequence[Path],
    declared: Mapping[str, str] | None = None,
) -> str:
    """Call gh with the arguments after the check passes and return what it printed."""
    check(gh_arguments, sources, declared)
    return gh(*gh_arguments)


def _usage_error(message: str) -> int:
    sys.stderr.write(f"{message}\n{USAGE}\n")
    return 2


def _report(checked: Checked) -> str:
    if not checked.findings:
        return "no measured number in the text, nothing to source\n"
    return "".join(
        f"{found.document}:{found.line}  {found.number.text}  <-  "
        f"{found.origin.source}:{found.origin.line}\n"
        for found in checked.findings
        if found.origin is not None
    )


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if "--" not in arguments:
        return _usage_error("missing the -- that ends the options and starts the gh arguments")
    split = arguments.index("--")
    options, gh_arguments = arguments[:split], arguments[split + 1 :]
    sources: list[Path] = []
    index = 0
    while index < len(options):
        option = options[index]
        if option == "--source" and index + 1 < len(options):
            sources.append(Path(options[index + 1]))
            index += 2
        elif option.startswith("--source="):
            sources.append(Path(option.split("=", 1)[1]))
            index += 1
        else:
            return _usage_error(f"cannot read the option {option}")
    try:
        checked = check(gh_arguments, sources)
        sys.stdout.write(_report(checked))
        sys.stdout.write(gh(*gh_arguments))
    except PostRefusedError as refused:
        sys.stderr.write(f"{refused}\n")
        return 1
    except GhError as failed:
        sys.stderr.write(f"{failed}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
