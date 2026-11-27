import re
from dataclasses import dataclass
from typing import Literal, cast

Kind = Literal["decimal", "percent", "dollars", "ratio"]

_INTEGERS = re.compile(r"\d+")

_NUMBER = re.compile(
    r"""
    (?P<dollars>\$\d{1,3}(?:,\d{3})+(?:\.\d+)?|\$\d+(?:\.\d+)?)
    |(?P<percent>(?<![\w.])\d+(?:\.\d+)?%)
    |(?P<ratio>(?<![\w./])\d+(?:/|[ \t]+(?:out[ \t]+of|of)[ \t]+)\d+(?![\w.]?\d|/\d))
    |(?P<decimal>(?<![\w.])(?:\d{1,3}(?:,\d{3})*\.\d+|\d+\.\d+)(?!\.\d))
    """,
    re.VERBOSE,
)


@dataclass(frozen=True, slots=True, eq=False)
class Measured:
    """A number as it stands in a text. Two ratios are equal when their two integers are, whatever
    the spelling; every other kind is equal when the kind and the digits are."""

    kind: Kind
    text: str

    @property
    def key(self) -> tuple[str, str]:
        if self.kind == "ratio":
            numerator, denominator = _INTEGERS.findall(self.text)
            return ("ratio", f"{int(numerator)}/{int(denominator)}")
        return (self.kind, self.text.replace(",", ""))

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
        Measured(cast("Kind", found.lastgroup), found.group()) for found in _NUMBER.finditer(line)
    ]


def locate(text: str) -> list[Located]:
    return [
        Located(number, line_number)
        for line_number, line in enumerate(text.splitlines(), start=1)
        for number in _scan(line)
    ]


def measured(text: str) -> list[Measured]:
    return [place.number for place in locate(text)]
