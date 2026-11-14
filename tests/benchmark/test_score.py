from typing import Any

from benchmark_support import FAKESHOP_SNAPSHOT, FAKESHOP_SOURCE, claim, result_of
from benchmarks.scoring.answers import AnswerFile, Case
from benchmarks.scoring.score import Counts, Outcome, score_case
from muninn.adapters.source_snapshot import tree_sha256


def test_the_fake_source_tree_hashes_to_the_snapshot_pinned_in_the_fake_answer() -> None:
    assert f"content-sha256:{tree_sha256(FAKESHOP_SOURCE)}" == FAKESHOP_SNAPSHOT


def test_a_perfect_result_scores_full_recall_and_precision(fakeshop: Case) -> None:
    result = result_of(
        claim("GET", "/health", "public"),
        claim("GET", "/products", "public"),
        claim("GET", "/products/{product_id}", "public"),
        claim("POST", "/products", "authenticated"),
        claim("DELETE", "/products/{product_id}", "authenticated"),
        claim("GET", "/admin/stats", "unknown"),
        claim("GET", "/legacy", "public"),
    )

    counts = score_case(fakeshop, result).counts

    assert counts == Counts(
        answers=6,
        correct=6,
        unknown=0,
        false_public=0,
        false_authenticated=0,
        missing=0,
        extra=0,
        public_total=3,
        public_caught=3,
    )
    assert (counts.recall, counts.precision) == (1.0, 1.0)


def test_each_kind_of_mistake_lands_in_its_own_count(fakeshop: Case) -> None:
    result = result_of(
        claim("get", "/health", "public"),
        claim("GET", "/products", "authenticated"),
        claim("GET", "/products/:productId", "public"),
        claim("POST", "/products/", "public"),
        claim("GET", "/admin/stats", "unknown"),
        claim("GET", "/metrics", "public"),
    )

    score = score_case(fakeshop, result)

    assert score.counts == Counts(
        answers=6,
        correct=3,
        unknown=0,
        false_public=1,
        false_authenticated=1,
        missing=1,
        extra=1,
        public_total=3,
        public_caught=2,
    )
    assert score.counts.recall == 2 / 3
    assert score.counts.precision == 2 / 3
    by_endpoint = {outcome.key: outcome.outcome for outcome in score.outcomes}
    assert by_endpoint[("GET", "/products")] is Outcome.FALSE_AUTHENTICATED
    assert by_endpoint[("POST", "/products")] is Outcome.FALSE_PUBLIC
    assert by_endpoint[("DELETE", "/products/{}")] is Outcome.MISSING
    assert score.extras == ((("GET", "/metrics"), "public"),)


def test_saying_unknown_is_counted_apart_from_being_wrong(fakeshop: Case) -> None:
    result = result_of(
        claim("GET", "/health", "unknown"),
        claim("POST", "/products", "unknown"),
        claim("DELETE", "/products/{product_id}", "unknown"),
        claim("GET", "/admin/stats", "authenticated"),
    )

    counts = score_case(fakeshop, result).counts

    assert (counts.unknown, counts.false_authenticated, counts.false_public) == (3, 1, 0)
    assert counts.public_caught == 0
    assert counts.recall == 0.0
    assert counts.precision is None


def test_calling_an_undecided_unknown_endpoint_public_counts_against_precision(
    fakeshop: Case,
) -> None:
    result = result_of(claim("GET", "/admin/stats", "public"))

    counts = score_case(fakeshop, result).counts

    assert counts.false_public == 1
    assert counts.precision == 0.0


def test_an_endpoint_listed_twice_with_different_access_counts_as_unknown(
    fakeshop: Case,
) -> None:
    result = result_of(
        claim("GET", "/health", "public"),
        claim("GET", "/health/", "authenticated"),
        claim("GET", "/health", "public"),
    )

    score = score_case(fakeshop, result)

    health = next(o for o in score.outcomes if o.key == ("GET", "/health"))
    assert (health.claim, health.outcome) == ("unknown", Outcome.UNKNOWN)


def test_an_empty_result_misses_everything_and_has_no_precision(fakeshop: Case) -> None:
    counts = score_case(fakeshop, result_of()).counts

    assert (counts.missing, counts.public_caught, counts.recall, counts.precision) == (
        6,
        0,
        0.0,
        None,
    )


def test_an_answer_without_public_endpoints_has_no_recall(fakeshop_raw: dict[str, Any]) -> None:
    only_protected = [e for e in fakeshop_raw["endpoints"] if e["status"] == "authenticated"]
    case = Case(
        id="locked",
        answers=AnswerFile.model_validate({**fakeshop_raw, "endpoints": only_protected}),
    )

    counts = score_case(case, result_of(claim("POST", "/products", "authenticated"))).counts

    assert (counts.recall, counts.precision) == (None, None)
    assert (counts.answers, counts.correct, counts.missing) == (2, 1, 1)
