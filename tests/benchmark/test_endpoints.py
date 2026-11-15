import pytest

from benchmarks.scoring.endpoints import normalize_endpoint
from muninn.core.results import normalize_path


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
