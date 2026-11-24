from pathlib import Path

import pytest
from langchain_core.tools import BaseTool

from muninn.flow.tools import SourceSandbox, build_tools


@pytest.fixture
def source(tmp_path: Path) -> Path:
    root = tmp_path / "source"
    (root / "api").mkdir(parents=True)
    (root / "api" / "users.py").write_text(
        "@token_required\ndef users(): ...\n\ndef books(): ...\n"
    )
    (root / "README.md").write_text("demo\n")
    (root / "image.bin").write_bytes(b"\xff\xfe\x00")
    (tmp_path / "secret.txt").write_text("outside-secret\n")
    return root


@pytest.fixture
def tools(source: Path) -> dict[str, BaseTool]:
    return {
        t.name: t for t in build_tools(SourceSandbox(source), ["list_files", "read_file", "grep"])
    }


def test_list_files_shows_directories_with_a_slash(tools: dict[str, BaseTool]) -> None:
    assert tools["list_files"].invoke({}) == "README.md\napi/\nimage.bin"


def test_list_files_does_not_tell_whether_a_folder_outside_the_source_exists(
    source: Path, tmp_path: Path, tools: dict[str, BaseTool]
) -> None:
    (tmp_path / "outside-folder").mkdir()
    (source / "to-existing").symlink_to(tmp_path / "outside-folder")
    (source / "to-missing").symlink_to(tmp_path / "no-such-folder")

    listing = tools["list_files"].invoke({}).splitlines()

    assert "to-existing" in listing
    assert "to-missing" in listing


def test_list_files_still_shows_a_link_to_a_folder_inside_the_source_with_a_slash(
    source: Path, tools: dict[str, BaseTool]
) -> None:
    (source / "alias").symlink_to(source / "api")

    assert "alias/" in tools["list_files"].invoke({}).splitlines()
    assert tools["list_files"].invoke({"path": "api"}) == "users.py"


def test_read_file_numbers_lines_and_honors_ranges(tools: dict[str, BaseTool]) -> None:
    whole = tools["read_file"].invoke({"path": "api/users.py"})
    ranged = tools["read_file"].invoke({"path": "api/users.py", "start_line": 2, "end_line": 2})

    assert whole == (
        "api/users.py (4 lines)\n1: @token_required\n2: def users(): ...\n3: \n4: def books(): ..."
    )
    assert ranged == "api/users.py (4 lines)\n2: def users(): ..."


def test_grep_reports_path_line_and_text_and_skips_binary_files(tools: dict[str, BaseTool]) -> None:
    assert tools["grep"].invoke({"pattern": "def \\w+"}) == (
        "api/users.py:2:def users(): ...\napi/users.py:4:def books(): ..."
    )
    assert tools["grep"].invoke({"pattern": "token", "path": "api/users.py"}) == (
        "api/users.py:1:@token_required"
    )
    assert tools["grep"].invoke({"pattern": "absent"}) == "(no matches)"


@pytest.mark.parametrize("path", ["../secret.txt", "api/../../secret.txt", "/etc/hosts"])
def test_paths_outside_the_source_are_rejected(tools: dict[str, BaseTool], path: str) -> None:
    for name in ("list_files", "read_file", "grep"):
        args = {"pattern": "x", "path": path} if name == "grep" else {"path": path}
        output = tools[name].invoke(args)
        assert output == f"error: {path!r} is outside the project source"


def test_a_symlink_that_leaves_the_source_is_rejected(
    tools: dict[str, BaseTool], source: Path, tmp_path: Path
) -> None:
    (source / "link.txt").symlink_to(tmp_path / "secret.txt")
    (source / "linkdir").symlink_to(tmp_path)

    assert (
        tools["read_file"].invoke({"path": "link.txt"}).startswith("error: 'link.txt' is outside")
    )
    assert tools["list_files"].invoke({"path": "linkdir"}).startswith("error: 'linkdir' is outside")
    assert "outside-secret" not in tools["grep"].invoke({"pattern": "outside"})


def test_bad_requests_come_back_as_errors_the_model_can_read(tools: dict[str, BaseTool]) -> None:
    assert tools["read_file"].invoke({"path": "nope.py"}) == "error: 'nope.py' does not exist"
    assert tools["read_file"].invoke({"path": "api"}) == "error: 'api' is not a file"
    assert (
        tools["list_files"].invoke({"path": "README.md"}) == "error: 'README.md' is not a directory"
    )
    assert (
        tools["read_file"].invoke({"path": "image.bin"})
        == "error: 'image.bin' is not a UTF-8 text file"
    )
    assert (
        tools["read_file"]
        .invoke({"path": "README.md", "start_line": 3, "end_line": 1})
        .startswith("error: line range")
    )
    assert tools["grep"].invoke({"pattern": "("}).startswith("error: invalid regular expression")


def test_only_the_tools_named_in_the_flow_are_built(source: Path) -> None:
    built = build_tools(SourceSandbox(source), ["grep"])

    assert [t.name for t in built] == ["grep"]


def test_line_count_counts_a_source_text_file_and_nothing_else(source: Path) -> None:
    sandbox = SourceSandbox(source)

    assert sandbox.line_count("api/users.py") == 4
    assert sandbox.line_count("./api/users.py") == 4
    for path in ("api", "image.bin", "missing.py", "../secret.txt", str(source.parent)):
        assert sandbox.line_count(path) is None


@pytest.mark.parametrize("path", ["a" * 300 + ".py", "a\x00b.py"])
def test_line_count_of_a_path_the_file_system_rejects_is_none(source: Path, path: str) -> None:
    assert SourceSandbox(source).line_count(path) is None
