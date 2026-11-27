import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from devgates.gh import GhError, gh
from devgates.numbers import Measured, Origin, trace

USAGE = "usage: python -m devgates.post [--source <file>]... -- <gh arguments>"
BODY_FILE_HINT = (
    "Write the body to a file and give it to gh with --body-file <file>; the check reads that file."
)


POSTING = frozenset(
    {
        ("issue", "create"),
        ("issue", "comment"),
        ("issue", "edit"),
        ("pr", "create"),
        ("pr", "comment"),
        ("pr", "edit"),
        ("pr", "review"),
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


def _split(argument: str) -> tuple[str, str | None]:
    """A flag and the value stuck to it in `--flag=value` or `-Fvalue`, if any."""
    if argument.startswith("--"):
        flag, equals, value = argument.partition("=")
        return (flag, value) if equals else (argument, None)
    if len(argument) > 2 and argument[:2] in ("-F", "-t", "-b"):
        return argument[:2], argument[2:]
    return argument, None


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
    if tuple(arguments[:2]) not in POSTING:
        shown = " ".join(arguments[:2]) or "(nothing)"
        raise PostRefusedError(
            f"refused: gh {shown} is not one of the commands that post a text "
            f"({', '.join(' '.join(command) for command in sorted(POSTING))}). "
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
    remaining = iter(arguments)
    for argument in remaining:
        flag, value = _split(argument)
        if flag in UNREADABLE_FLAGS or flag.startswith("--fill"):
            raise _refuse_text_the_check_cannot_read(flag)
        if flag in ("--body-file", "-F", "--title", "-t"):
            value = value if value is not None else next(remaining, None)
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


def check(gh_arguments: Sequence[str], sources: Sequence[Path]) -> Checked:
    """Read the body the gh arguments name and the sources, and raise UnsourcedNumbersError when a
    measured number of the body or the title is in none of the sources."""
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
    if documents.title is not None:
        texts.append(("--title", documents.title))
    findings = [
        Finding(label, item.number, item.line, text.splitlines()[item.line - 1], item.origin)
        for label, text in texts
        for item in trace(text, held)
    ]
    unsourced = [found for found in findings if found.origin is None]
    if unsourced:
        raise UnsourcedNumbersError(unsourced, sources_given=bool(sources))
    return Checked(findings)


def post(gh_arguments: Sequence[str], sources: Sequence[Path]) -> str:
    """Call gh with the arguments after the check passes and return what it printed."""
    check(gh_arguments, sources)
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
