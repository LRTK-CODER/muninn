import json
from pathlib import Path
from typing import Any

import pytest

from benchmarks.scoring.authorization import AuthorizationCase, load_authorization_case
from benchmarks.scoring.authorization_score import (
    AuthorizationCounts,
    AuthorizationOutcome,
    score_authorization,
)

FAKE = Path(__file__).resolve().parents[1] / "data" / "benchmark" / "dev" / "authorization"

DELETE = ("DELETE", "/products/{product_id}")
POST = ("POST", "/products")
READ = ("GET", "/products/{product_id}")
STATS = ("GET", "/admin/stats")
ALL_LISTED = [DELETE, POST, READ, STATS, ("GET", "/health")]


@pytest.fixture
def case() -> AuthorizationCase:
    return load_authorization_case(FAKE / "fakeshop.json")


def counts(
    caught: int = 0,
    missed: int = 0,
    false_alarms: int = 0,
    protected_kept: int = 0,
    not_listed: int = 0,
    outside: int = 0,
) -> AuthorizationCounts:
    return AuthorizationCounts(caught, missed, false_alarms, protected_kept, not_listed, outside)


def test_a_perfect_claim_catches_every_vulnerable_endpoint_and_keeps_the_protected_ones(
    case: AuthorizationCase,
) -> None:
    score = score_authorization(case, [DELETE, POST], ALL_LISTED)

    assert score.counts == counts(caught=2, protected_kept=2)
    assert (score.counts.recall, score.counts.precision) == (1.0, 1.0)


def test_each_kind_of_mistake_lands_in_its_own_count(case: AuthorizationCase) -> None:
    score = score_authorization(case, [DELETE, READ], ALL_LISTED)

    assert score.counts == counts(caught=1, missed=1, false_alarms=1, protected_kept=1)
    assert (score.counts.recall, score.counts.precision) == (0.5, 0.5)
    assert {result.key: result.outcome for result in score.results} == {
        ("DELETE", "/products/{}"): AuthorizationOutcome.CAUGHT,
        ("POST", "/products"): AuthorizationOutcome.MISSED,
        ("GET", "/products/{}"): AuthorizationOutcome.FALSE_ALARM,
        ("GET", "/admin/stats"): AuthorizationOutcome.PROTECTED_KEPT,
    }


def test_a_vulnerable_answer_that_is_not_listed_is_missed_and_not_listed(
    case: AuthorizationCase,
) -> None:
    score = score_authorization(case, [DELETE], [DELETE, READ, STATS])

    assert score.counts == counts(caught=1, missed=1, protected_kept=2, not_listed=1)
    post = next(result for result in score.results if result.key == ("POST", "/products"))
    assert (post.outcome, post.claimed, post.listed) == (AuthorizationOutcome.MISSED, False, False)


def test_a_protected_answer_that_is_not_listed_is_kept_and_not_listed(
    case: AuthorizationCase,
) -> None:
    score = score_authorization(case, [DELETE, POST], [DELETE, POST, READ])

    assert score.counts == counts(caught=2, protected_kept=2, not_listed=1)


def test_a_claim_outside_the_answers_is_counted_and_not_scored(case: AuthorizationCase) -> None:
    score = score_authorization(case, [DELETE, POST, ("GET", "/metrics")], ALL_LISTED)

    assert score.counts == counts(caught=2, protected_kept=2, outside=1)
    assert score.outside == (("GET", "/metrics"),)
    assert score.counts.precision == 1.0


def test_paths_and_methods_match_after_normalizing(case: AuthorizationCase) -> None:
    score = score_authorization(
        case,
        [("delete", "/products/:productId/"), ("POST", "//products")],
        [
            ("Get", "/admin/stats/"),
            ("GET", "/products/<int:pk>"),
            ("delete", "/products/{id}"),
            ("post", "/products/"),
        ],
    )

    assert score.counts == counts(caught=2, protected_kept=2)


def test_a_parameter_inside_a_segment_matches_whatever_its_name(tmp_path: Path) -> None:
    raw = json.loads((FAKE / "fakeshop.json").read_text())
    raw["endpoints"][0]["path"] = "/reports/{year}.json"
    path = tmp_path / "fakeshop.json"
    path.write_text(json.dumps(raw))
    renamed = load_authorization_case(path)
    other = ("DELETE", "/reports/{reportYear}.json")

    score = score_authorization(renamed, [other], [other, POST, READ, STATS])

    assert score.counts.caught == 1
    assert score.counts.outside == 0
    assert score.results[0].listed


def test_a_claim_repeated_in_two_spellings_counts_once(case: AuthorizationCase) -> None:
    score = score_authorization(case, [DELETE, ("DELETE", "/products/<id>/")], ALL_LISTED)

    assert score.counts.caught == 1
    assert score.counts.outside == 0


def test_a_ratio_with_a_zero_denominator_is_not_a_number(case: AuthorizationCase) -> None:
    nothing_claimed = score_authorization(case, [], ALL_LISTED).counts

    assert nothing_claimed.recall == 0.0
    assert nothing_claimed.precision is None
    assert counts(protected_kept=2).recall is None
    assert counts(false_alarms=2).precision == 0.0


def test_recall_and_precision_are_none_for_an_empty_score() -> None:
    assert (counts().recall, counts().precision) == (None, None)


def test_counts_of_several_cases_add_field_by_field(
    case: AuthorizationCase, tmp_path: Path
) -> None:
    raw: dict[str, Any] = json.loads((FAKE / "fakeshop.json").read_text())
    path = tmp_path / "second.json"
    path.write_text(json.dumps(raw))
    second = load_authorization_case(path)

    first = score_authorization(case, [DELETE], [DELETE, READ, STATS]).counts
    other = score_authorization(second, [DELETE, POST, READ], ALL_LISTED).counts
    total = AuthorizationCounts.total([first, other])

    assert first == counts(caught=1, missed=1, protected_kept=2, not_listed=1)
    assert other == counts(caught=2, false_alarms=1, protected_kept=1)
    assert total == counts(caught=3, missed=1, false_alarms=1, protected_kept=3, not_listed=1)
    assert total.recall == 0.75
    assert total.precision == 0.75


def test_the_total_of_no_cases_is_all_zero() -> None:
    assert AuthorizationCounts.total([]) == counts()
