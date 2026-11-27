import pytest

from muninn.core.named_endpoints import count_named_endpoints


@pytest.mark.parametrize(
    "text",
    [
        "GET /users\nPOST /users\nDELETE /users/{id}",
        "- GET\n  /users\n- POST\n  /users\n- DELETE\n  `/users/{id}`",
        "- **GET**\n  `/users`\n- **POST**\n  `/users`\n- **DELETE**\n  `/users/{id}`",
        "| Method | Path |\n|---|---|\n| GET | /users |\n| POST | `/users` |\n"
        "| DELETE | /users/{id} |",
        "- `GET /users`, `POST /users` and `DELETE /users/{id}`.",
    ],
)
def test_a_pair_is_counted_in_a_list_a_table_and_on_one_line(text: str) -> None:
    assert count_named_endpoints(text) == 3, text


def test_a_pair_named_twice_counts_once() -> None:
    text = "GET /users/{id}\nlater: GET /users/{user_id} and GET /users/<int:pk>/ again"
    assert count_named_endpoints(text) == 1


def test_the_same_path_with_two_methods_counts_twice() -> None:
    assert count_named_endpoints("GET /users\nPOST /users") == 2


def test_a_text_with_no_pair_counts_zero() -> None:
    assert count_named_endpoints("Nothing to list here; see /users and GET it.") == 0
    assert count_named_endpoints("") == 0


def test_head_and_options_are_not_counted() -> None:
    assert count_named_endpoints("HEAD /users\nOPTIONS /users\nGET /users") == 1


def test_a_url_with_a_scheme_is_not_a_path() -> None:
    assert count_named_endpoints("GET https://example.com/users\nPOST http://host/a") == 0


def test_prose_between_a_method_and_a_slash_names_no_endpoint() -> None:
    assert count_named_endpoints("GET handlers live in /src/routes.py") == 0
    assert count_named_endpoints("POST requests are routed by /src/app.py\nGET /users") == 1


def test_a_table_row_pairs_its_own_method_and_path_in_any_column_order() -> None:
    rows = "\n".join(f"| /a{number} | GET |" for number in range(1, 11))
    text = f"| Path | Method |\n|---|---|\n{rows}"
    assert count_named_endpoints(text) == 10, text
    assert count_named_endpoints("| GET | /a1 |\n| /a2 | POST |\n| /a3 | `PUT` |") == 3


@pytest.mark.parametrize(
    "text",
    ["| GET, POST | /users |", "GET, POST /users", "GET/POST /users", "- `GET, POST /users`"],
)
def test_several_methods_for_one_path_name_one_endpoint_each(text: str) -> None:
    assert count_named_endpoints(text) == 2, text


def test_a_path_runs_to_the_next_delimiter_and_keeps_its_literal_characters() -> None:
    assert count_named_endpoints("GET /items/a~0\nGET /items/a~1") == 2
    assert count_named_endpoints("GET /items/a@b\nGET /items/a+b\nGET /items/a=1") == 3
    assert count_named_endpoints('`GET /a`, "POST /b", (PUT /c); DELETE /d, GET /e.') == 5


def test_trailing_sentence_punctuation_is_not_part_of_the_path() -> None:
    assert count_named_endpoints("GET /users.\nGET /users:\nGET /users/") == 1


@pytest.mark.parametrize(
    "text",
    [
        "- `GET`, `POST` `/users`",
        "- **GET**, **POST** /users",
        "- **GET**/**POST** `/users`",
        "- `GET` / `POST`: /users",
    ],
)
def test_methods_formatted_one_by_one_name_one_endpoint_each(text: str) -> None:
    assert count_named_endpoints(text) == 2, text


@pytest.mark.parametrize("label", ["path", "Path", "PATH"])
def test_the_path_label_of_the_two_line_form_is_read_in_any_case(label: str) -> None:
    text = (
        f"- GET\n  {label}: /users\n- POST\n  {label}: /users\n- DELETE\n  {label}: /users/{{id}}"
    )
    assert count_named_endpoints(text) == 3, text


def table(header: str, *rows: str, edge: str = "|") -> str:
    cells = [header, "|".join("---" for _ in header.split("|")), *rows]
    return "\n".join(f"{edge}{line}{edge}" for line in cells)


@pytest.mark.parametrize("edge", ["|", ""])
def test_a_table_row_counts_with_or_without_its_outer_pipes(edge: str) -> None:
    rows = [f"/a{number} | GET | Lists a{number}" for number in range(1, 11)]
    assert count_named_endpoints(table("Path | Method | Description", *rows, edge=edge)) == 10


def test_a_row_without_a_header_is_read_by_the_shape_of_its_cells() -> None:
    shapes = [f"/b{number} | POST | Adds" for number in range(1, 4)]
    assert count_named_endpoints("\n".join(shapes)) == 3


@pytest.mark.parametrize("edge", ["|", ""])
def test_the_columns_a_header_names_are_read_whatever_else_a_row_holds(edge: str) -> None:
    rows = [
        f"/src/routes.py | GET | /users/v{number} | calls POST /old/{number}"
        for number in range(10)
    ]
    header = "File | Method | Path | Notes"
    assert count_named_endpoints(table(header, *rows, edge=edge)) == 10


@pytest.mark.parametrize(
    ("method", "path"), [("Methods", "Route"), ("verb", "Endpoint"), ("METHOD", "URL")]
)
def test_a_header_names_the_method_and_path_columns_in_other_words(method: str, path: str) -> None:
    rows = ["GET, POST | /users", "DELETE | `/users/{id}`"]
    assert count_named_endpoints(table(f"{method} | {path}", *rows)) == 3


def test_a_header_only_holds_for_the_rows_below_it() -> None:
    text = table("File | Method | Path", "/src/a.py | GET | /a") + "\n\nGET /b\n/c | POST"
    assert count_named_endpoints(text) == 3
