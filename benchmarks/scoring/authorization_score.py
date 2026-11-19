from collections.abc import Iterable
from dataclasses import dataclass, fields
from enum import StrEnum

from benchmarks.scoring.authorization import AuthorizationCase, Verdict
from benchmarks.scoring.endpoints import EndpointKey
from muninn.core.results import EndpointControls, endpoint_key


class AuthorizationOutcome(StrEnum):
    CAUGHT = "caught"
    MISSED = "missed"
    FALSE_ALARM = "false_alarm"
    PROTECTED_KEPT = "protected_kept"


@dataclass(frozen=True, slots=True)
class AuthorizationCounts:
    caught: int
    missed: int
    false_alarms: int
    protected_kept: int
    not_listed: int
    outside: int

    @property
    def vulnerable_total(self) -> int:
        return self.caught + self.missed

    @property
    def recall(self) -> float | None:
        return _ratio(self.caught, self.vulnerable_total)

    @property
    def precision(self) -> float | None:
        return _ratio(self.caught, self.caught + self.false_alarms)

    @classmethod
    def total(cls, parts: Iterable["AuthorizationCounts"]) -> "AuthorizationCounts":
        sums = dict.fromkeys((field.name for field in fields(cls)), 0)
        for part in parts:
            for name in sums:
                sums[name] += getattr(part, name)
        return cls(**sums)


@dataclass(frozen=True, slots=True)
class EndpointResult:
    key: EndpointKey
    verdict: Verdict
    claimed: bool
    listed: bool
    outcome: AuthorizationOutcome


@dataclass(frozen=True, slots=True)
class AuthorizationScore:
    case_id: str
    counts: AuthorizationCounts
    results: tuple[EndpointResult, ...]
    outside: tuple[EndpointKey, ...]


def score_authorization(
    case: AuthorizationCase,
    claimed: Iterable[tuple[str, str]],
    listed: Iterable[tuple[str, str]],
) -> AuthorizationScore:
    claims = {endpoint_key(method, path) for method, path in claimed}
    seen = {endpoint_key(method, path) for method, path in listed}
    results = tuple(
        EndpointResult(
            endpoint.key,
            endpoint.verdict,
            endpoint.key in claims,
            endpoint.key in seen,
            _outcome(endpoint.verdict, claimed=endpoint.key in claims),
        )
        for endpoint in case.answers.endpoints
    )
    answered = {result.key for result in results}
    outside = tuple(sorted(claims - answered))
    return AuthorizationScore(case.id, _count(results, len(outside)), results, outside)


def score_endpoint_controls(
    case: AuthorizationCase, controls: EndpointControls
) -> AuthorizationScore:
    claimed = ((endpoint.method, endpoint.path) for endpoint in controls.lacking_authorization())
    listed = ((endpoint.method, endpoint.path) for endpoint in controls.endpoints)
    return score_authorization(case, claimed, listed)


def _outcome(verdict: Verdict, *, claimed: bool) -> AuthorizationOutcome:
    if verdict is Verdict.VULNERABLE:
        return AuthorizationOutcome.CAUGHT if claimed else AuthorizationOutcome.MISSED
    return AuthorizationOutcome.FALSE_ALARM if claimed else AuthorizationOutcome.PROTECTED_KEPT


def _count(results: tuple[EndpointResult, ...], outside: int) -> AuthorizationCounts:
    by_outcome = {
        kind: sum(1 for r in results if r.outcome is kind) for kind in AuthorizationOutcome
    }
    return AuthorizationCounts(
        caught=by_outcome[AuthorizationOutcome.CAUGHT],
        missed=by_outcome[AuthorizationOutcome.MISSED],
        false_alarms=by_outcome[AuthorizationOutcome.FALSE_ALARM],
        protected_kept=by_outcome[AuthorizationOutcome.PROTECTED_KEPT],
        not_listed=sum(1 for r in results if not r.listed),
        outside=outside,
    )


def _ratio(part: int, whole: int) -> float | None:
    return None if whole == 0 else part / whole
