import pytest

from benchmarks.scoring.endpoints import normalize_endpoint
from muninn.core.results import endpoint_key, normalize_path


@pytest.mark.parametrize(
    ("written", "normalized"),
    [
        ("/users/v1", "/users/v1"),
        ("users/v1", "/users/v1"),
        ("/users/v1/", "/users/v1"),
        ("//users///v1", "/users/v1"),
        ("/users/v1?debug=1", "/users/v1"),
        ("/users/v1#top", "/users/v1"),
        ("/", "/"),
        ("", "/"),
        ("/books/v1/{book_title}", "/books/v1/{}"),
        ("/books/v1/<book_title>", "/books/v1/{}"),
        ("/books/v1/<string:book_title>", "/books/v1/{}"),
        ("/books/v1/:book_title", "/books/v1/{}"),
        ("/files/{path:.+}/meta", "/files/{}/meta"),
        ("/Users/V1", "/Users/V1"),
        ("/v1:publish", "/v1:publish"),
    ],
)
def test_paths_are_compared_in_one_spelling(written: str, normalized: str) -> None:
    assert normalize_path(written) == normalized


def test_the_method_is_upper_cased_and_paired_with_the_path() -> None:
    assert normalize_endpoint(" get ", "/a/{id}/") == ("GET", "/a/{}")


def test_the_same_path_with_another_method_is_another_endpoint() -> None:
    assert normalize_endpoint("GET", "/a") != normalize_endpoint("POST", "/a")


def test_a_parameter_inside_a_segment_is_written_without_its_name() -> None:
    assert normalize_endpoint("GET", "/reports/{year}.json") == normalize_endpoint(
        "GET", "/reports/{reportYear}.json"
    )
    assert normalize_endpoint("GET", "/reports/{year}.json") == ("GET", "/reports/{}.json")


@pytest.mark.parametrize(
    ("method", "path"),
    [
        (" get ", "/a/{id}/"),
        ("GET", "/reports/{year}.json"),
        ("GET", "/a/{y}-{m}"),
        ("GET", "/a/<int:id>"),
        ("GET", "/a/:id?x=1"),
        ("GET", ""),
    ],
)
def test_the_scorer_keys_an_endpoint_as_the_product_does(method: str, path: str) -> None:
    assert normalize_endpoint(method, path) == endpoint_key(method, path)
