from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

from cvss import CVSS3, CVSS4

type Rating = Literal["none", "low", "medium", "high", "critical"]

_IMPACT = ("H", "L", "N")
_BANDS: tuple[tuple[float, Rating], ...] = (
    (9.0, "critical"),
    (7.0, "high"),
    (4.0, "medium"),
    (0.1, "low"),
)


class CvssVersion(StrEnum):
    V3_1 = "3.1"
    V4_0 = "4.0"


@dataclass(frozen=True, slots=True)
class CvssScore:
    score: float
    rating: Rating


class CvssVectorError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class _Spec:
    metrics: dict[str, tuple[str, ...]]
    ordered: bool
    scorer: Callable[[str], Any]


_SPECS = {
    CvssVersion.V3_1: _Spec(
        metrics={
            "AV": ("N", "A", "L", "P"),
            "AC": ("L", "H"),
            "PR": ("N", "L", "H"),
            "UI": ("N", "R"),
            "S": ("U", "C"),
            "C": _IMPACT,
            "I": _IMPACT,
            "A": _IMPACT,
        },
        ordered=False,
        scorer=CVSS3,
    ),
    CvssVersion.V4_0: _Spec(
        metrics={
            "AV": ("N", "A", "L", "P"),
            "AC": ("L", "H"),
            "AT": ("N", "P"),
            "PR": ("N", "L", "H"),
            "UI": ("N", "P", "A"),
            "VC": _IMPACT,
            "VI": _IMPACT,
            "VA": _IMPACT,
            "SC": _IMPACT,
            "SI": _IMPACT,
            "SA": _IMPACT,
        },
        ordered=True,
        scorer=CVSS4,
    ),
}


def base_score(version: CvssVersion, vector: str) -> CvssScore:
    """Check a base vector of the version and score it; the error names every problem."""
    spec = _SPECS[version]
    prefix = f"CVSS:{version}"
    problems: list[str] = []
    parts = vector.split("/")
    head = parts.pop(0) if parts[0].startswith("CVSS:") else None
    if head != prefix:
        problems.append(f"the vector must start with '{prefix}/', got {head or vector!r}")

    given: dict[str, str] = {}
    for part in parts:
        name, separator, value = part.partition(":")
        if not (name and separator and value):
            problems.append(f"{part!r} is not a NAME:VALUE metric")
        elif name not in spec.metrics:
            problems.append(
                f"{name!r} is not a base metric of CVSS {version}; "
                f"the base metrics are {', '.join(spec.metrics)}"
            )
        elif name in given:
            problems.append(f"metric {name} is given more than once")
        else:
            given[name] = value
            if value not in spec.metrics[name]:
                problems.append(
                    f"metric {name} takes {', '.join(spec.metrics[name])}, got {value!r}"
                )

    missing = [name for name in spec.metrics if name not in given]
    if missing:
        problems.append(f"missing base metrics: {', '.join(missing)}")
    if spec.ordered and list(given) != [name for name in spec.metrics if name in given]:
        problems.append(f"the metrics must be in the order {', '.join(spec.metrics)}")
    if problems:
        raise CvssVectorError("; ".join(problems))

    rebuilt = "/".join([prefix, *(f"{name}:{given[name]}" for name in spec.metrics)])
    score = float(spec.scorer(rebuilt).base_score)
    return CvssScore(score, _rating(score))


def _rating(score: float) -> Rating:
    return next((rating for floor, rating in _BANDS if score >= floor), "none")
