from dataclasses import dataclass
from enum import StrEnum

from benchmarks.scoring.answers import Case
from benchmarks.scoring.endpoints import Access, EndpointKey, normalize_endpoint
from muninn.core.results import EndpointAuth


class Outcome(StrEnum):
    CORRECT = "correct"
    UNKNOWN = "unknown"
    FALSE_PUBLIC = "false_public"
    FALSE_AUTHENTICATED = "false_authenticated"
    MISSING = "missing"


@dataclass(frozen=True, slots=True)
class Counts:
    answers: int
    correct: int
    unknown: int
    false_public: int
    false_authenticated: int
    missing: int
    extra: int
    public_total: int
    public_caught: int

    @property
    def recall(self) -> float | None:
        return None if self.public_total == 0 else self.public_caught / self.public_total

    @property
    def precision(self) -> float | None:
        called_public = self.public_caught + self.false_public
        return None if called_public == 0 else self.public_caught / called_public


@dataclass(frozen=True, slots=True)
class EndpointOutcome:
    key: EndpointKey
    answer: Access
    claim: Access | None
    outcome: Outcome


@dataclass(frozen=True, slots=True)
class CaseScore:
    case_id: str
    counts: Counts
    outcomes: tuple[EndpointOutcome, ...]
    extras: tuple[tuple[EndpointKey, Access], ...]


def score_case(case: Case, result: EndpointAuth) -> CaseScore:
    claims = _claims(result)
    outcomes: list[EndpointOutcome] = []
    for endpoint in case.answers.endpoints:
        expected = endpoint.status.access
        if expected is not None:
            claim = claims.get(endpoint.key)
            outcomes.append(
                EndpointOutcome(endpoint.key, expected, claim, _outcome(expected, claim))
            )
    answered = {endpoint.key for endpoint in case.answers.endpoints}
    extras = tuple((key, claim) for key, claim in sorted(claims.items()) if key not in answered)
    return CaseScore(case.id, _count(outcomes, len(extras)), tuple(outcomes), extras)


def _claims(result: EndpointAuth) -> dict[EndpointKey, Access]:
    claims: dict[EndpointKey, Access] = {}
    for endpoint in result.endpoints:
        key = normalize_endpoint(endpoint.method, endpoint.path)
        if key in claims and claims[key] != endpoint.access:
            claims[key] = "unknown"
        else:
            claims[key] = endpoint.access
    return claims


def _outcome(expected: Access, claim: Access | None) -> Outcome:
    if claim is None:
        return Outcome.MISSING
    if claim == expected:
        return Outcome.CORRECT
    if claim == "unknown":
        return Outcome.UNKNOWN
    if claim == "public":
        return Outcome.FALSE_PUBLIC
    return Outcome.FALSE_AUTHENTICATED


def _count(outcomes: list[EndpointOutcome], extra: int) -> Counts:
    by_outcome = {kind: sum(1 for o in outcomes if o.outcome is kind) for kind in Outcome}
    expected_public = [o for o in outcomes if o.answer == "public"]
    return Counts(
        answers=len(outcomes),
        correct=by_outcome[Outcome.CORRECT],
        unknown=by_outcome[Outcome.UNKNOWN],
        false_public=by_outcome[Outcome.FALSE_PUBLIC],
        false_authenticated=by_outcome[Outcome.FALSE_AUTHENTICATED],
        missing=by_outcome[Outcome.MISSING],
        extra=extra,
        public_total=len(expected_public),
        public_caught=sum(1 for o in expected_public if o.claim == "public"),
    )
