import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, cast

Kind = Literal["decimal", "percent", "dollars", "ratio"]

_INTEGERS = re.compile(r"\d+")

_GROUPED = r"(?:\d{1,3}(?:,\d{3})+|\d+)"
_SIGN = r"(?:(?<![^\s(\[{=`\"'*|,])[-\u2212])?"

_NUMBER = re.compile(
    "|".join(
        [
            rf"(?P<dollars>{_SIGN}\$(?:\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?|\d+(?:\.\d+)?))",
            rf"(?P<percent>{_SIGN}(?<![\w.]){_GROUPED}(?:\.\d+)?%)",
            rf"(?P<ratio>(?<![\w./]){_GROUPED}(?:/|[ \t]+(?:out[ \t]+of|of)[ \t]+){_GROUPED}"
            r"(?![\w.]?\d|/\d))",
            rf"(?P<decimal>{_SIGN}(?<![\w.])(?:\d{{1,3}}(?:,\d{{3}})*\.\d+|\d+\.\d+)(?!\d|\.\d))",
        ]
    )
)


_BLANKED = [
    re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://[^\s<>\"'`)\]]+"),
    re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"),
    re.compile(r"(?<![\w:.])\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?Z?"),
    re.compile(r"(?<![\w.])v?\d+(?:\.\d+){2,}(?:-[A-Za-z][\w.]*)?"),
    re.compile(
        r"(?i)(?<![\w.])(?:[a-z]+:)?"
        r"(?:gpt|claude|gemini|llama|mistral|grok|qwen|deepseek|codex)-[\w.\-]*\w"
    ),
    re.compile(
        r"(?i)\bcvss[ :v]*(?:3\.[01]|4\.0)(?!\d)"
        r"(?:\s*(?:,|/|&|and|과|와)\s*(?:3\.[01]|4\.0)(?!\d))*"
    ),
    re.compile(r"(?i)\b(?:python|node|version|release|section|step|chapter)\s+v?\d+(?:\.\d+)+"),
    re.compile(r"§\s*\d+(?:\.\d+)+"),
    re.compile(r"\d+(?:\.\d+)+\s*절"),
]

_TOKEN = re.compile(r"\S+")
_EDGE = re.compile(r"^[`'\"(\[<*_]*(?P<core>.*?)[`'\")\]>*,;:.!?]*$", re.DOTALL)
_FILE_ENDING = re.compile(
    r"\.(?:md|py|json|jsonl|txt|yaml|yml|toml|tsv|csv|sh|db|log|lock|html|ts|js|rs|cfg|ini|xml)$"
)
_ROOTED = re.compile(r"^(?:/|~/|\.{1,2}/|\.[A-Za-z_])")


def _is_path_or_file_name(core: str) -> bool:
    if "/" in core:
        if _ROOTED.match(core):
            return True
        last = core.rsplit("/", 1)[1]
        return bool(re.match(r"[A-Za-z_]", core)) and (
            core.count("/") >= 2 or _FILE_ENDING.search(last) is not None
        )
    return _FILE_ENDING.search(core) is not None


def _blank(line: str, start: int, end: int) -> str:
    return line[:start] + "_" * (end - start) + line[end:]


def _without_names(line: str) -> str:
    for pattern in _BLANKED:
        line = pattern.sub(lambda found: "_" * len(found.group()), line)
    for token in _TOKEN.finditer(line):
        edges = _EDGE.match(token.group())
        if edges is not None and _is_path_or_file_name(edges.group("core")):
            start = token.start() + edges.start("core")
            line = _blank(line, start, start + len(edges.group("core")))
    return line


@dataclass(frozen=True, slots=True, eq=False)
class Measured:
    """A number as it stands in a text. Two ratios are equal when their two integers are, whatever
    the spelling; every other kind is equal when the kind and the digits are."""

    kind: Kind
    text: str

    @property
    def key(self) -> tuple[str, str]:
        if self.kind == "ratio":
            numerator, denominator = _INTEGERS.findall(self.text.replace(",", ""))
            return ("ratio", f"{int(numerator)}/{int(denominator)}")
        return (self.kind, self.text.replace(",", "").replace("\u2212", "-"))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Measured) and self.key == other.key

    def __hash__(self) -> int:
        return hash(self.key)


@dataclass(frozen=True, slots=True)
class Located:
    number: Measured
    line: int


def _scan(line: str) -> list[Measured]:
    return [
        Measured(cast("Kind", found.lastgroup), found.group())
        for found in _NUMBER.finditer(_without_names(line))
    ]


def locate(text: str) -> list[Located]:
    return [
        Located(number, line_number)
        for line_number, line in enumerate(text.splitlines(), start=1)
        for number in _scan(line)
    ]


def measured(text: str) -> list[Measured]:
    return [place.number for place in locate(text)]


@dataclass(frozen=True, slots=True)
class Origin:
    source: str
    line: int


@dataclass(frozen=True, slots=True)
class Traced:
    number: Measured
    line: int
    origin: Origin | None


def trace(body: str, sources: Mapping[str, str]) -> list[Traced]:
    """Each measured number of the body with the first source line that holds it, or None."""
    held: dict[Measured, Origin] = {}
    for name, text in sources.items():
        for place in locate(text):
            held.setdefault(place.number, Origin(name, place.line))
    return [Traced(place.number, place.line, held.get(place.number)) for place in locate(body)]


def unsourced(body: str, sources: Mapping[str, str]) -> list[Measured]:
    return [item.number for item in trace(body, sources) if item.origin is None]
