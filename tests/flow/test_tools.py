import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from langchain_core.tools import BaseTool

from folder_cases import (
    UNSENDABLE_MARK,
    UNSENDABLE_NOTE,
    KoreanNames,
    list_with_unencodable_name,
)
from muninn.flow.tools import (
    EXCERPT_CHUNK_CHARACTERS,
    SandboxError,
    SourceSandbox,
    build_tools,
)
from traced_memory import peak_of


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


LINE_BREAKS = ["\n", "\r\n", "\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]
CHUNK = EXCERPT_CHUNK_CHARACTERS


@pytest.mark.parametrize("position", [CHUNK - 1, CHUNK, CHUNK + 1])
@pytest.mark.parametrize("line_break", LINE_BREAKS, ids=repr)
def test_every_line_break_str_splitlines_knows_ends_a_line_wherever_it_falls(
    tmp_path: Path, line_break: str, position: int
) -> None:
    content = "x" * position + line_break + "second" + line_break + "third"
    (tmp_path / "f.txt").write_bytes(content.encode())
    sandbox = SourceSandbox(tmp_path)

    assert content.splitlines() == ["x" * position, "second", "third"]
    assert sandbox.read_file("f.txt") == (
        f"f.txt (3 lines)\n1: {'x' * position}\n2: second\n3: third"
    )
    assert sandbox.read_file("f.txt", 2, 3) == "f.txt (3 lines)\n2: second\n3: third"
    assert sandbox.line_count("f.txt") == 3
    assert sandbox.grep("^(second|third)$") == "f.txt:2:second\nf.txt:3:third"


@pytest.mark.parametrize("tail", ["\r\n", "\r\r\n", "\r\n\n", "\rz", "\r"])
def test_a_line_break_pair_split_by_a_chunk_boundary_is_still_read_as_one_or_two_lines(
    tmp_path: Path, tail: str
) -> None:
    content = "x" * (CHUNK - 1) + tail
    (tmp_path / "f.txt").write_bytes(content.encode())
    lines = content.splitlines()

    assert SourceSandbox(tmp_path).line_count("f.txt") == len(lines)
    assert SourceSandbox(tmp_path).read_file("f.txt").startswith(f"f.txt ({len(lines)} lines)\n")


def test_empty_files_and_files_without_a_final_line_break(tmp_path: Path) -> None:
    sandbox = SourceSandbox(tmp_path)
    (tmp_path / "empty.txt").write_bytes(b"")
    (tmp_path / "open.txt").write_bytes(b"one\ntwo")
    (tmp_path / "blank.txt").write_bytes(b"\n\n\n")

    assert sandbox.read_file("empty.txt") == "empty.txt (0 lines)\n(no lines in range)"
    assert sandbox.line_count("empty.txt") == 0
    assert sandbox.grep("^", "open.txt") == "open.txt:1:one\nopen.txt:2:two"
    assert sandbox.read_file("open.txt") == "open.txt (2 lines)\n1: one\n2: two"
    assert sandbox.read_file("blank.txt") == "blank.txt (3 lines)\n1: \n2: \n3: "
    assert sandbox.read_file("open.txt", 3, 5) == "open.txt (2 lines)\n(no lines in range)"


def test_read_file_stops_after_2000_lines_and_reports_the_total(tmp_path: Path) -> None:
    (tmp_path / "f.txt").write_text("".join(f"l{i}\n" for i in range(1, 2501)))
    sandbox = SourceSandbox(tmp_path)

    whole = sandbox.read_file("f.txt").splitlines()
    tail = sandbox.read_file("f.txt", 2000).splitlines()

    assert whole[0] == "f.txt (2500 lines)"
    assert (whole[1], whole[-1], len(whole)) == ("1: l1", "2000: l2000", 2001)
    assert (tail[1], tail[-1], len(tail)) == ("2000: l2000", "2500: l2500", 502)
    assert sandbox.read_file("f.txt", 2400, 3000).splitlines()[-1] == "2500: l2500"
    assert sandbox.read_file("f.txt", 2501, 2600) == "f.txt (2500 lines)\n(no lines in range)"


def test_read_file_cuts_the_output_at_100000_characters(tmp_path: Path) -> None:
    (tmp_path / "f.txt").write_text(("a" * 40_000 + "\n") * 3)
    (tmp_path / "huge.txt").write_text("b" * 150_000 + "\nsecond\n")

    assert SourceSandbox(tmp_path).read_file("f.txt") == (
        f"f.txt (3 lines)\n1: {'a' * 40_000}\n2: {'a' * 40_000}\n"
        "... output cut at line 2; read the next range"
    )
    assert SourceSandbox(tmp_path).read_file("huge.txt") == (
        "huge.txt (2 lines)\n... output cut at line 0; read the next range"
    )
    assert SourceSandbox(tmp_path).read_file("huge.txt", 2, 2) == "huge.txt (2 lines)\n2: second"


@pytest.mark.parametrize(
    "content",
    [
        b"\xffmatch\nmatch\n",
        b"match\n" * 5 + b"\xff" + b"match\n",
        b"match\nmatch\n\xff",
        b"match\n\xe2\x82",
    ],
    ids=["start", "middle", "end", "cut_short_character"],
)
def test_a_file_with_a_byte_that_is_not_utf8_anywhere_is_not_a_text_file(
    tmp_path: Path, content: bytes
) -> None:
    (tmp_path / "bad.txt").write_bytes(content)
    (tmp_path / "good.txt").write_bytes(b"match\n")
    sandbox = SourceSandbox(tmp_path)

    for start, end in [(1, None), (1, 1), (2, 2), (99, 100)]:
        with pytest.raises(SandboxError, match=r"'bad\.txt' is not a UTF-8 text file"):
            sandbox.read_file("bad.txt", start, end)
    assert sandbox.line_count("bad.txt") is None
    assert sandbox.grep("match") == "good.txt:1:match"
    assert sandbox.grep("match", "bad.txt") == "(no matches)"


def test_a_file_with_200_matches_and_then_a_bad_byte_adds_no_match(tmp_path: Path) -> None:
    (tmp_path / "a-bad.txt").write_bytes(b"match\n" * 300 + b"x\n" * 100_000 + b"\xff")
    (tmp_path / "b-good.txt").write_bytes(b"match\n" * 3)

    assert (
        SourceSandbox(tmp_path).grep("match")
        == "b-good.txt:1:match\nb-good.txt:2:match\nb-good.txt:3:match"
    )


def test_grep_stops_after_200_matches_in_the_order_of_the_walk(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hit\n" * 150)
    (tmp_path / "b.txt").write_text("hit\n" * 150)
    sandbox = SourceSandbox(tmp_path)

    found = sandbox.grep("hit").splitlines()

    assert found[:150] == [f"a.txt:{n}:hit" for n in range(1, 151)]
    assert found[150:200] == [f"b.txt:{n}:hit" for n in range(1, 51)]
    assert found[200:] == ["... stopped after 200 matches"]
    (tmp_path / "b.txt").write_text("hit\n" * 50)
    assert sandbox.grep("hit").splitlines()[-1] == "... stopped after 200 matches"
    (tmp_path / "b.txt").write_text("hit\n" * 49)
    assert sandbox.grep("hit").splitlines()[-1] == "b.txt:49:hit"


MEMORY_LINES = 200_000
MEMORY_MARGIN = 2_000_000


@pytest.fixture
def big_file(tmp_path: Path) -> Path:
    file = tmp_path / "big.txt"
    file.write_text("".join(f"{n:09d} " + "x" * 89 + "\n" for n in range(1, MEMORY_LINES + 1)))
    assert file.stat().st_size >= 10 * MEMORY_MARGIN
    return file


@pytest.mark.parametrize("call", ["read_file", "read_tail", "grep_all", "grep_none", "line_count"])
def test_reading_a_big_file_does_not_load_it(tmp_path: Path, big_file: Path, call: str) -> None:
    sandbox = SourceSandbox(tmp_path)
    calls: dict[str, Callable[[], Any]] = {
        "read_file": lambda: sandbox.read_file("big.txt"),
        "read_tail": lambda: sandbox.read_file("big.txt", MEMORY_LINES - 5, MEMORY_LINES + 9),
        "grep_all": lambda: sandbox.grep("^", "big.txt"),
        "grep_none": lambda: sandbox.grep("absent", "."),
        "line_count": lambda: sandbox.line_count("big.txt"),
    }

    used, result = peak_of(calls[call])

    assert used < MEMORY_MARGIN
    expected: dict[str, Callable[[Any], bool]] = {
        "read_file": lambda r: r.startswith(f"big.txt ({MEMORY_LINES} lines)\n1: 000000001 "),
        "read_tail": lambda r: r.endswith(f"{MEMORY_LINES}: {MEMORY_LINES:09d} " + "x" * 89),
        "grep_all": lambda r: r.endswith("... stopped after 200 matches"),
        "grep_none": lambda r: r == "(no matches)",
        "line_count": lambda r: r == MEMORY_LINES,
    }
    assert expected[call](result)


OVERSIZED_LINE = 4_000_000


@pytest.mark.parametrize("call", ["read_file", "line_count"])
def test_a_file_with_one_oversized_line_holds_it_at_most_twice(tmp_path: Path, call: str) -> None:
    (tmp_path / "min.js").write_text("// header\n" + "y" * OVERSIZED_LINE + "\n")
    sandbox = SourceSandbox(tmp_path)
    calls: dict[str, Callable[[], Any]] = {
        "read_file": lambda: sandbox.read_file("min.js", 1, 1),
        "line_count": lambda: sandbox.line_count("min.js"),
    }

    used, result = peak_of(calls[call])

    assert used < 2.5 * OVERSIZED_LINE
    assert result == ("min.js (2 lines)\n1: // header" if call == "read_file" else 2)


def test_the_note_constant_holds_the_line_the_agent_is_shown() -> None:
    from muninn.flow import tools as module

    assert module.UNSENDABLE_NOTE == UNSENDABLE_NOTE
    assert module.UNSENDABLE_MARK == UNSENDABLE_MARK


def test_a_reply_that_can_be_sent_comes_back_as_the_same_string() -> None:
    from muninn.flow.tools import sendable

    reply = "caf\u00e9 \U0001f600 back\\slash\n"

    assert sendable(reply) is reply


def test_list_files_escapes_a_name_that_is_not_utf8_and_says_so(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    list_with_unencodable_name(monkeypatch, source)
    tools = {t.name: t for t in build_tools(SourceSandbox(source), ["list_files"])}

    reply = tools["list_files"].invoke({})

    assert reply == (
        "README.md\napi/\nimage.bin\nnotes\\udcff.txt" + UNSENDABLE_MARK + "\n" + UNSENDABLE_NOTE
    )
    reply.encode("utf-8")


def test_a_tool_reply_with_a_lone_surrogate_is_escaped_and_says_so(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(SourceSandbox, "grep", lambda self, pattern, path=".": "bad\udcff.py:1:hit")
    tools = {t.name: t for t in build_tools(SourceSandbox(source), ["grep"])}

    reply = tools["grep"].invoke({"pattern": "hit"})

    assert reply == "bad\\udcff.py:1:hit" + UNSENDABLE_MARK + "\n" + UNSENDABLE_NOTE
    reply.encode("utf-8")


def test_an_error_reply_with_a_lone_surrogate_is_escaped_and_says_so(source: Path) -> None:
    tools = {t.name: t for t in build_tools(SourceSandbox(source), ["grep"])}

    reply = tools["grep"].invoke({"pattern": "[\udcff-a"})

    assert reply == (
        "error: invalid regular expression: bad character range \\udcff-a at position 1"
        + UNSENDABLE_MARK
        + "\n"
        + UNSENDABLE_NOTE
    )
    reply.encode("utf-8")


UNUSUAL_NAMES = [
    "with space.py",
    "caf\u00e9.py",
    "\u540d\u524d.py",
    "smile-\U0001f600.py",
    "back\\slash.py",
    "notes\\udcff.txt",
]


@pytest.mark.parametrize("name", UNUSUAL_NAMES)
def test_names_that_are_valid_but_unusual_come_back_exactly_as_the_sandbox_gives_them(
    source: Path, name: str
) -> None:
    (source / name).write_text("hit\n", encoding="utf-8")
    sandbox = SourceSandbox(source)
    tools = {t.name: t for t in build_tools(sandbox, ["list_files", "read_file", "grep"])}

    assert tools["list_files"].invoke({}) == sandbox.list_files()
    assert tools["grep"].invoke({"pattern": "hit"}) == sandbox.grep("hit")
    assert tools["read_file"].invoke({"path": name}) == sandbox.read_file(name)
    assert name in tools["list_files"].invoke({})
    assert UNSENDABLE_NOTE not in tools["list_files"].invoke({})


@pytest.fixture
def source_with_a_name_that_is_not_utf8(source: Path) -> tuple[Path, str]:
    name = os.fsdecode(b"notes\xff.txt")
    try:
        (source / name).write_text("hit\n", encoding="utf-8")
    except OSError as error:
        pytest.skip(f"this file system refuses a file name that is not UTF-8: {error}")
    return source, name


def test_a_real_file_with_a_name_that_is_not_utf8_is_listed_escaped_with_the_note(
    source_with_a_name_that_is_not_utf8: tuple[Path, str],
) -> None:
    source, _ = source_with_a_name_that_is_not_utf8
    tools = {t.name: t for t in build_tools(SourceSandbox(source), ["list_files"])}

    reply = tools["list_files"].invoke({})

    assert reply == (
        "README.md\napi/\nimage.bin\nnotes\\udcff.txt" + UNSENDABLE_MARK + "\n" + UNSENDABLE_NOTE
    )
    reply.encode("utf-8")


def test_a_real_file_with_a_name_that_is_not_utf8_is_named_escaped_by_grep(
    source_with_a_name_that_is_not_utf8: tuple[Path, str],
) -> None:
    source, _ = source_with_a_name_that_is_not_utf8
    tools = {t.name: t for t in build_tools(SourceSandbox(source), ["grep"])}

    reply = tools["grep"].invoke({"pattern": "^hit$"})

    assert reply == "notes\\udcff.txt:1:hit" + UNSENDABLE_MARK + "\n" + UNSENDABLE_NOTE
    reply.encode("utf-8")


def test_reading_a_normal_file_next_to_a_name_that_is_not_utf8_is_unchanged(
    source_with_a_name_that_is_not_utf8: tuple[Path, str],
) -> None:
    source, _ = source_with_a_name_that_is_not_utf8
    sandbox = SourceSandbox(source)
    tools = {t.name: t for t in build_tools(sandbox, ["read_file"])}

    assert tools["read_file"].invoke({"path": "README.md"}) == sandbox.read_file("README.md")


def test_an_error_reply_with_such_a_character_still_starts_with_error_and_marks_its_first_line(
    source: Path,
) -> None:
    tools = {t.name: t for t in build_tools(SourceSandbox(source), ["grep"])}

    reply = tools["grep"].invoke({"pattern": "[\udcff-a"})

    assert reply.startswith("error: ")
    assert reply.split("\n")[0].endswith(UNSENDABLE_MARK)


def test_a_name_that_is_not_utf8_is_told_apart_from_one_that_spells_its_escape(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (source / "notes\\udcff.txt").write_text("hit\n", encoding="utf-8")
    list_with_unencodable_name(monkeypatch, source)
    tools = {t.name: t for t in build_tools(SourceSandbox(source), ["list_files"])}

    lines = tools["list_files"].invoke({}).split("\n")

    assert lines[3:5] == ["notes\\udcff.txt", "notes\\udcff.txt" + UNSENDABLE_MARK]
    assert lines[3] != lines[4]


def test_a_real_file_with_a_name_that_is_not_utf8_is_told_apart_from_its_escape_twin(
    source_with_a_name_that_is_not_utf8: tuple[Path, str],
) -> None:
    source, _ = source_with_a_name_that_is_not_utf8
    (source / "notes\\udcff.txt").write_text("miss\n", encoding="utf-8")
    tools = {t.name: t for t in build_tools(SourceSandbox(source), ["list_files", "grep"])}

    listing = tools["list_files"].invoke({}).split("\n")
    matches = tools["grep"].invoke({"pattern": "^hit$"})

    assert listing[3:5] == ["notes\\udcff.txt", "notes\\udcff.txt" + UNSENDABLE_MARK]
    assert listing[3] != listing[4]
    assert matches == "notes\\udcff.txt:1:hit" + UNSENDABLE_MARK + "\n" + UNSENDABLE_NOTE


def test_a_long_reply_that_can_be_sent_is_checked_without_copying_it() -> None:
    from muninn.flow.tools import sendable

    reply = "x" * 15_000_000

    used, result = peak_of(lambda: sendable(reply))

    assert result is reply
    assert used < 1_000_000


@pytest.mark.parametrize(
    ("written", "turned_back"),
    [
        ("a\\udcbc.py", "a\udcbc.py"),
        ("\\udcbc\\udcb3\\udcc1\\udca4.py", "\udcbc\udcb3\udcc1\udca4.py"),
        ("dir\\udcbc/file\\udcb3.py", "dir\udcbc/file\udcb3.py"),
        ("a\\uDCBC.py", "a\udcbc.py"),
        ("a\\udcBc.py", "a\udcbc.py"),
        ("a\\uDcFF.py", "a\udcff.py"),
        ("a\\udc80", "a\udc80"),
        ("a\\udcff", "a\udcff"),
        ("a\\udc7f.py", "a\\udc7f.py"),
        ("a\\udc00.py", "a\\udc00.py"),
        ("a\\udd80.py", "a\\udd80.py"),
        ("a\\udb80.py", "a\\udb80.py"),
        ("a\\ue080.py", "a\\ue080.py"),
        ("a\\udcf.py", "a\\udcf.py"),
        ("a\\udcgg.py", "a\\udcgg.py"),
        ("a\\udcbc\\udc7f.py", "a\udcbc\\udc7f.py"),
        ("x\\y\\udcffz", "x\\y\udcffz"),
        ("a\\\\udcff.py", "a\\\udcff.py"),
        ("a\\udcffff.py", "a\udcffff.py"),
        ("\\n\\t\\x41.py", "\\n\\t\\x41.py"),
        ("plain/path.py", "plain/path.py"),
        ("", ""),
    ],
)
def test_the_escapes_of_bytes_that_are_not_utf8_are_turned_back_into_those_bytes(
    written: str, turned_back: str
) -> None:
    from muninn.flow.tools import with_bad_bytes_restored

    assert with_bad_bytes_restored(written) == turned_back


def test_a_file_whose_own_name_spells_an_escape_is_read_by_that_name(source: Path) -> None:
    (source / "notes\\udcff.txt").write_text("hit\n", encoding="utf-8")
    sandbox = SourceSandbox(source)
    tools = {t.name: t for t in build_tools(sandbox, ["list_files", "read_file", "grep"])}

    assert tools["read_file"].invoke({"path": "notes\\udcff.txt"}) == (
        "notes\\udcff.txt (1 lines)\n1: hit"
    )
    assert tools["grep"].invoke({"pattern": "hit", "path": "notes\\udcff.txt"}) == (
        "notes\\udcff.txt:1:hit"
    )
    assert sandbox.line_count("notes\\udcff.txt") == 1
    assert not sandbox.is_directory("notes\\udcff.txt")
    assert tools["list_files"].invoke({}) == "README.md\napi/\nimage.bin\nnotes\\udcff.txt"


@pytest.mark.parametrize(
    "written",
    [
        "missing\\udcff.txt",
        "api/missing\\udcbc\\udcb3.py",
        "\\udcff",
        "README.md\\udcff",
        "\\udc7f.txt",
        "\\udd80.txt",
        "api\\udcbc/users.py",
    ],
)
def test_a_path_with_an_escape_that_matches_nothing_gives_the_error_of_a_missing_path(
    source: Path, written: str
) -> None:
    sandbox = SourceSandbox(source)
    tools = {t.name: t for t in build_tools(sandbox, ["list_files", "read_file", "grep"])}
    message = f"{written!r} does not exist"

    for call in (
        lambda: sandbox.read_file(written),
        lambda: sandbox.list_files(written),
        lambda: sandbox.grep("x", written),
        lambda: sandbox.excerpt(written, 1, None, 100),
        lambda: sandbox.is_directory(written),
    ):
        with pytest.raises(SandboxError) as refused:
            call()
        assert str(refused.value) == message
    assert sandbox.line_count(written) is None
    assert tools["read_file"].invoke({"path": written}) == f"error: {message}"
    assert tools["list_files"].invoke({"path": written}) == f"error: {message}"
    assert tools["grep"].invoke({"pattern": "x", "path": written}) == f"error: {message}"


@pytest.mark.parametrize(
    "written",
    [
        "\\udcff/../../secret.txt",
        "api/\\udcbc/../../../secret.txt",
        "../secret.txt\\udcff",
        "\\udcbc\\udcb3/../../secret.txt",
    ],
)
def test_a_path_that_leaves_the_source_through_an_escaped_spelling_is_refused(
    source: Path, written: str
) -> None:
    tools = {t.name: t for t in build_tools(SourceSandbox(source), ["read_file", "grep"])}

    for answer in (
        tools["read_file"].invoke({"path": written}),
        tools["grep"].invoke({"pattern": "outside", "path": written}),
    ):
        assert answer.startswith("error: ")
        assert "outside-secret" not in answer


def test_a_name_that_is_not_utf8_and_points_out_of_the_source_is_refused_when_spelled_escaped(
    source: Path, tmp_path: Path
) -> None:
    name = os.fsdecode(b"link\xff")
    outside_folder = tmp_path / "outside-folder"
    outside_folder.mkdir()
    (outside_folder / "inner.txt").write_text("outside-secret\n", encoding="utf-8")
    try:
        (source / name).symlink_to(tmp_path / "secret.txt")
        (source / os.fsdecode(b"dir\xff")).symlink_to(outside_folder)
    except OSError as error:
        pytest.skip(f"this file system refuses a file name that is not UTF-8: {error}")
    tools = {
        t.name: t for t in build_tools(SourceSandbox(source), ["list_files", "read_file", "grep"])
    }

    answers = [
        tools["read_file"].invoke({"path": "link\\udcff"}),
        tools["grep"].invoke({"pattern": "outside", "path": "link\\udcff"}),
        tools["list_files"].invoke({"path": "dir\\udcff"}),
        tools["read_file"].invoke({"path": "dir\\udcff/inner.txt"}),
        tools["grep"].invoke({"pattern": "outside", "path": "dir\\udcff"}),
    ]

    for answer in answers:
        assert answer.startswith("error: ")
        assert "outside-secret" not in answer


def test_the_shown_spelling_of_a_folder_with_a_name_that_is_not_utf8_lists_what_is_in_it(
    source: Path,
) -> None:
    names = KoreanNames(source)
    tools = {t.name: t for t in build_tools(SourceSandbox(source), ["list_files"])}

    root = tools["list_files"].invoke({})
    inside = tools["list_files"].invoke({"path": names.folder_shown})

    assert root == (
        "README.md\napi/\nimage.bin\n"
        + names.folder_shown
        + "/"
        + UNSENDABLE_MARK
        + "\n"
        + UNSENDABLE_NOTE
    )
    assert inside == names.file_shown + UNSENDABLE_MARK + "\n" + UNSENDABLE_NOTE
    assert tools["list_files"].invoke({"path": names.folder_shown + "/"}) == inside


def test_the_shown_spelling_of_a_file_with_a_name_that_is_not_utf8_is_read(source: Path) -> None:
    names = KoreanNames(source)
    shown = f"{names.folder_shown}/{names.file_shown}"
    tools = {t.name: t for t in build_tools(SourceSandbox(source), ["read_file"])}

    reply = tools["read_file"].invoke({"path": shown})

    assert (
        reply
        == f"{shown} (3 lines)\n1: first\n2: SECRET_KEY = 'in a file with an EUC-KR name'\n3: last"
    )
    reply.encode("utf-8")


def test_the_shown_spelling_of_a_file_with_a_name_that_is_not_utf8_is_read_by_line_range(
    source: Path,
) -> None:
    names = KoreanNames(source)
    shown = f"{names.folder_shown}/{names.file_shown}"
    sandbox = SourceSandbox(source)
    tools = {t.name: t for t in build_tools(sandbox, ["read_file"])}

    assert tools["read_file"].invoke({"path": shown, "start_line": 2, "end_line": 2}) == (
        f"{shown} (3 lines)\n2: SECRET_KEY = 'in a file with an EUC-KR name'"
    )
    assert sandbox.line_count(shown) == 3
    assert sandbox.excerpt(shown, 3, None, 100).text == "last\n"
    assert not sandbox.is_directory(shown)
    assert sandbox.is_directory(names.folder_shown)


@pytest.mark.parametrize("scope", ["file", "folder"])
def test_grep_with_the_shown_spelling_of_a_name_that_is_not_utf8_finds_the_line(
    source: Path, scope: str
) -> None:
    names = KoreanNames(source)
    shown = f"{names.folder_shown}/{names.file_shown}"
    tools = {t.name: t for t in build_tools(SourceSandbox(source), ["grep"])}

    reply = tools["grep"].invoke(
        {"pattern": "^SECRET_KEY", "path": shown if scope == "file" else names.folder_shown}
    )

    assert reply == (
        f"{shown}:2:SECRET_KEY = 'in a file with an EUC-KR name'"
        + UNSENDABLE_MARK
        + "\n"
        + UNSENDABLE_NOTE
    )


def test_a_file_with_the_literal_spelling_is_opened_before_the_name_that_is_not_utf8(
    source: Path,
) -> None:
    names = KoreanNames(source)
    shown = f"{names.folder_shown}/{names.file_shown}"
    (source / names.folder_shown).mkdir()
    (source / names.folder_shown / names.file_shown).write_text("literal\n", encoding="utf-8")
    tools = {t.name: t for t in build_tools(SourceSandbox(source), ["read_file", "grep"])}

    assert tools["read_file"].invoke({"path": shown}) == f"{shown} (1 lines)\n1: literal"
    assert tools["grep"].invoke({"pattern": "literal", "path": shown}) == f"{shown}:1:literal"


REFUSED_BY_THE_FILE_SYSTEM = [
    pytest.param("a" * 300, id="a component of 300 characters"),
    pytest.param("api/" + "b" * 300 + "/users.py", id="a long component inside a folder"),
    pytest.param("notes\x00.txt", id="a NUL character"),
    pytest.param("\\udcbc" * 43, id="43 escapes of bad bytes, 258 characters"),
    pytest.param("api/" + "\\udcb3" * 43 + ".py", id="43 escapes inside a folder"),
]


@pytest.mark.parametrize("written", REFUSED_BY_THE_FILE_SYSTEM)
def test_a_path_the_file_system_refuses_to_look_up_gives_the_error_of_a_missing_path(
    source: Path, written: str
) -> None:
    tools = {
        t.name: t for t in build_tools(SourceSandbox(source), ["list_files", "read_file", "grep"])
    }
    message = f"error: {written!r} does not exist"

    assert tools["list_files"].invoke({"path": written}) == message
    assert tools["read_file"].invoke({"path": written}) == message
    assert tools["grep"].invoke({"pattern": "x", "path": written}) == message


@pytest.mark.parametrize("written", REFUSED_BY_THE_FILE_SYSTEM)
def test_a_path_the_file_system_refuses_to_look_up_is_not_found_by_the_sandbox(
    source: Path, written: str
) -> None:
    sandbox = SourceSandbox(source)

    for call in (
        lambda: sandbox.is_directory(written),
        lambda: sandbox.excerpt(written, 1, None, 100),
        lambda: sandbox.read_file(written),
    ):
        with pytest.raises(SandboxError) as refused:
            call()
        assert str(refused.value) == f"{written!r} does not exist"
    assert sandbox.line_count(written) is None


def test_a_path_the_file_system_refuses_is_named_with_the_mount_of_the_sandbox(
    source: Path,
) -> None:
    sandbox = SourceSandbox(source, "/target")

    with pytest.raises(SandboxError) as refused:
        sandbox.read_file("a" * 300)

    assert str(refused.value) == f"{'/target/' + 'a' * 300!r} does not exist"


@pytest.mark.parametrize("tool", ["list_files", "read_file", "grep"])
def test_a_name_of_22_korean_characters_in_euc_kr_is_opened_by_its_shown_spelling(
    source: Path, tool: str
) -> None:
    names = KoreanNames(source, stem="설정" * 11)
    shown = f"{names.folder_shown}/{names.file_shown}"
    assert len(names.file_shown) > 255
    tools = {
        t.name: t for t in build_tools(SourceSandbox(source), ["list_files", "read_file", "grep"])
    }
    expected = {
        "list_files": names.file_shown + UNSENDABLE_MARK + "\n" + UNSENDABLE_NOTE,
        "read_file": (
            f"{shown} (3 lines)\n1: first\n2: SECRET_KEY = 'in a file with an EUC-KR name'\n3: last"
        ),
        "grep": (
            f"{shown}:2:SECRET_KEY = 'in a file with an EUC-KR name'"
            + UNSENDABLE_MARK
            + "\n"
            + UNSENDABLE_NOTE
        ),
    }[tool]
    arguments = {
        "list_files": {"path": names.folder_shown},
        "read_file": {"path": shown},
        "grep": {"pattern": "^SECRET_KEY", "path": shown},
    }[tool]

    assert tools[tool].invoke(arguments) == expected
