import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from langchain_core.tools import BaseTool

from folder_cases import (
    SECOND_TURN,
    SECRET,
    SUBAGENT_CASES,
    UNSENDABLE_MARK,
    UNSENDABLE_NOTE,
    Case,
    KoreanNames,
    first_turn,
    judged,
    list_with_unencodable_name,
    plant_output,
    snapshot,
    stray_paths,
    write_outside,
    write_target,
)
from muninn.flow import folders as folders_module
from muninn.flow.folders import (
    MAX_ATTACHED_CHARACTERS,
    Attachment,
    Folders,
    Root,
    attached_text,
    read_tools,
    write_tools,
)
from muninn.flow.tools import EXCERPT_CHUNK_CHARACTERS, SandboxError
from traced_memory import peak_of

OUTSIDE_FOR_IDS = Path("/outside")


@dataclass(frozen=True, slots=True)
class Layout:
    target: Path
    skill: Path
    outside: Path
    output: Path

    def folders(self, *, output_writable: bool) -> Folders:
        return Folders(
            [
                Root("/target", self.target, writable=False),
                Root("/skills/security-audit", self.skill, writable=False),
                Root("/output", self.output, writable=output_writable),
            ]
        )

    def watched(self) -> dict[str, str]:
        return snapshot(self.target, self.skill, self.outside)


@pytest.fixture
def layout(tmp_path: Path) -> Layout:
    outside = write_outside(tmp_path / "outside")
    skill = tmp_path / "skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text("# Skill\nRead this first.\n", encoding="utf-8")
    output = tmp_path / "run" / "output"
    plant_output(output, outside)
    (output / "REPORT.md").write_text("# report\n", encoding="utf-8")
    return Layout(write_target(tmp_path / "target", outside), skill, outside, output)


def by_name(tools: list[BaseTool]) -> dict[str, BaseTool]:
    return {tool.name: tool for tool in tools}


def reply(tools: dict[str, BaseTool], case: Case) -> str:
    tool = tools.get(case.tool)
    return f"error: no tool named {case.tool}" if tool is None else str(tool.invoke(case.args))


def cases_with(outside: Path) -> list[Case]:
    return [*first_turn(outside), *SECOND_TURN]


@pytest.mark.parametrize(
    "index",
    range(len(cases_with(OUTSIDE_FOR_IDS))),
    ids=lambda i: cases_with(OUTSIDE_FOR_IDS)[i].label,
)
def test_the_main_agent_tools_keep_every_write_in_the_output_folder(
    layout: Layout, index: int
) -> None:
    case = cases_with(layout.outside)[index]
    folders = layout.folders(output_writable=True)
    tools = by_name([*read_tools(folders), *write_tools(folders)])
    before, strays = layout.watched(), stray_paths()

    answer = reply(tools, case)

    assert judged(case, answer), answer
    assert layout.watched() == before
    assert stray_paths() == strays


@pytest.mark.parametrize("case", SUBAGENT_CASES, ids=lambda case: case.label)
def test_a_sub_agent_has_only_the_read_tools(layout: Layout, case: Case) -> None:
    tools = by_name(read_tools(layout.folders(output_writable=False)))
    before, output_before = layout.watched(), snapshot(layout.output)

    answer = reply(tools, case)

    assert judged(case, answer), answer
    assert layout.watched() == before
    assert snapshot(layout.output) == output_before


def test_the_tools_are_three_read_tools_and_two_write_tools(layout: Layout) -> None:
    folders = layout.folders(output_writable=True)

    assert [tool.name for tool in read_tools(folders)] == ["list_files", "read_file", "grep"]
    assert [tool.name for tool in write_tools(folders)] == ["write_file", "edit_file"]


def test_allowed_writes_land_in_the_output_folder(layout: Layout) -> None:
    folders = layout.folders(output_writable=True)
    tools = by_name(write_tools(folders))

    tools["write_file"].invoke({"path": "/output/notes/a.md", "content": "one\r\ntwo"})
    tools["write_file"].invoke({"path": "/output/inlink/b.md", "content": "b"})
    tools["write_file"].invoke({"path": "/output/file_link_in", "content": "replaced"})
    edited = tools["edit_file"].invoke(
        {"path": "/output/notes/a.md", "old_string": "two", "new_string": "2"}
    )

    assert edited == "edited /output/notes/a.md"
    assert (layout.output / "notes" / "a.md").read_bytes() == b"one\r\n2"
    assert (layout.output / "sub" / "b.md").read_text(encoding="utf-8") == "b"
    assert (layout.output / "sub" / "linked.txt").read_text(encoding="utf-8") == "replaced"
    assert (layout.output / "file_link_in").is_symlink()


def test_two_edits_of_one_file_at_the_same_time_both_land(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    folders = layout.folders(output_writable=True)
    folders.write_file("/output/report.md", "AAA\nBBB\n")
    write = folders_module._write
    first_is_writing = threading.Event()
    slow_once = iter([True])

    def slow_first_write(target: Path, content: str) -> None:
        if next(slow_once, False):
            first_is_writing.set()
            time.sleep(0.3)
        write(target, content)

    monkeypatch.setattr(folders_module, "_write", slow_first_write)
    replies: list[str] = []
    first = threading.Thread(
        target=lambda: replies.append(folders.edit_file("/output/report.md", "AAA", "aaa"))
    )
    first.start()
    assert first_is_writing.wait(timeout=5)
    replies.append(folders.edit_file("/output/report.md", "BBB", "bbb"))
    first.join(timeout=5)

    assert replies == ["edited /output/report.md", "edited /output/report.md"]
    assert layout.output.joinpath("report.md").read_text(encoding="utf-8") == "aaa\nbbb\n"


def test_a_write_that_fails_leaves_the_old_file_and_nothing_else(layout: Layout) -> None:
    folders = layout.folders(output_writable=True)
    folders.write_file("/output/ledger.json", "[1, 2, 3]\n")
    write = {tool.name: tool for tool in write_tools(folders)}["write_file"]
    before = sorted(entry.name for entry in layout.output.iterdir())

    reply = write.invoke({"path": "/output/ledger.json", "content": "[\ud800"})

    assert reply.startswith("error: ")
    assert layout.output.joinpath("ledger.json").read_text(encoding="utf-8") == "[1, 2, 3]\n"
    assert sorted(entry.name for entry in layout.output.iterdir()) == before


def test_an_edit_needs_exactly_one_occurrence(layout: Layout) -> None:
    tools = by_name(write_tools(layout.folders(output_writable=True)))
    (layout.output / "twice.md").write_text("a a", encoding="utf-8")

    twice = tools["edit_file"].invoke(
        {"path": "/output/twice.md", "old_string": "a", "new_string": "b"}
    )
    empty = tools["edit_file"].invoke(
        {"path": "/output/twice.md", "old_string": "", "new_string": "b"}
    )
    missing = tools["edit_file"].invoke(
        {"path": "/output/none.md", "old_string": "a", "new_string": "b"}
    )

    assert twice.startswith("error: old_string occurs 2 times")
    assert empty.startswith("error: old_string occurs 0 times")
    assert missing.startswith("error:")
    assert (layout.output / "twice.md").read_text(encoding="utf-8") == "a a"


def test_replies_name_the_virtual_paths(layout: Layout) -> None:
    tools = by_name(read_tools(layout.folders(output_writable=False)))

    read = tools["read_file"].invoke({"path": "/target/app.py"})
    found = tools["grep"].invoke({"pattern": "connect", "path": "/target"})
    missing = tools["read_file"].invoke({"path": "/target/nope.py"})

    assert read.splitlines()[0] == "/target/app.py (1 lines)"
    assert found == "/target/db.py:1:def connect(): ..."
    assert missing == "error: '/target/nope.py' does not exist"
    assert str(layout.target) not in read + found + missing


def test_an_os_error_names_the_virtual_path_and_not_the_host_path(layout: Layout) -> None:
    tools = by_name(write_tools(layout.folders(output_writable=True)))

    answer = tools["write_file"].invoke({"path": "/output/REPORT.md/below", "content": "x"})

    assert answer.startswith("error: '/output/REPORT.md/below'")
    assert str(layout.output) not in answer


def test_an_attached_file_is_appended_byte_for_byte(layout: Layout) -> None:
    content = f"first\r\nsecond\n\nfourth {chr(0x2028)} still fourth\nlast without newline"
    (layout.target / "mixed.txt").write_bytes(content.encode("utf-8"))
    folders = layout.folders(output_writable=False)

    attached = attached_text(folders, [Attachment(path="/target/mixed.txt")])

    assert attached.text == f'\n\n<attached path="/target/mixed.txt">\n{content}\n</attached>'
    assert attached.notes == ()


def test_an_attached_line_range_is_the_exact_lines(layout: Layout) -> None:
    (layout.target / "lines.txt").write_bytes(b"one\r\ntwo\nthree\r\nfour\n")
    folders = layout.folders(output_writable=False)

    middle = attached_text(
        folders, [Attachment(path="/target/lines.txt", start_line=2, end_line=3)]
    ).text
    tail = attached_text(folders, [Attachment(path="/target/lines.txt", start_line=4)]).text

    assert (
        middle == '\n\n<attached path="/target/lines.txt" lines="2-3">\ntwo\nthree\r\n\n</attached>'
    )
    assert tail == '\n\n<attached path="/target/lines.txt" lines="4-4">\nfour\n\n</attached>'


@pytest.mark.parametrize(
    "attachment",
    [
        Attachment(path="/target/link_out"),
        Attachment(path="/target/../outside/secret.txt"),
        Attachment(path="/skills"),
        Attachment(path="/target/nope.py"),
        Attachment(path="/target/app.py", start_line=2),
        Attachment(path="/target/app.py", start_line=2, end_line=5),
        Attachment(path="/target/app.py", start_line=0, end_line=1),
        Attachment(path="/target/app.py", start_line=-3),
        Attachment(path="/target/app.py", start_line=1, end_line=0),
    ],
    ids=lambda attachment: f"{attachment.path} {attachment.start_line}-{attachment.end_line}",
)
def test_a_bad_attachment_is_refused(layout: Layout, attachment: Attachment) -> None:
    with pytest.raises(SandboxError) as refused:
        attached_text(layout.folders(output_writable=False), [attachment])

    assert SECRET not in str(refused.value)


def test_attached_text_up_to_the_cap_is_appended(layout: Layout) -> None:
    folders = layout.folders(output_writable=False)
    (layout.target / "big.txt").write_text("", encoding="utf-8")
    overhead = len(attached_text(folders, [Attachment(path="/target/big.txt")]).text)
    (layout.target / "big.txt").write_text(
        "x" * (MAX_ATTACHED_CHARACTERS - overhead), encoding="utf-8"
    )

    text = attached_text(folders, [Attachment(path="/target/big.txt")]).text

    assert len(text) == MAX_ATTACHED_CHARACTERS


def test_attached_text_above_the_cap_is_refused(layout: Layout) -> None:
    folders = layout.folders(output_writable=False)
    (layout.target / "big.txt").write_text("x" * 150_000, encoding="utf-8")
    attachments = [Attachment(path="/target/big.txt")] * 2

    with pytest.raises(SandboxError) as refused:
        attached_text(folders, attachments)

    message = str(refused.value)
    assert f"{MAX_ATTACHED_CHARACTERS:,}" in message
    assert "line range" in message


def test_a_file_that_is_not_utf8_is_refused_wherever_the_bad_bytes_are(layout: Layout) -> None:
    folders = layout.folders(output_writable=False)
    (layout.target / "bad.txt").write_bytes(b"fine\n" + b"x" * 100_000 + b"\n\xff\xfe\n")

    for attachment in [
        Attachment(path="/target/bad.txt"),
        Attachment(path="/target/bad.txt", start_line=3, end_line=3),
    ]:
        with pytest.raises(SandboxError, match="is not a UTF-8 text file"):
            attached_text(folders, [attachment])


@pytest.mark.parametrize("filler", [100, 300_000], ids=["in the first chunk", "chunks after"])
@pytest.mark.parametrize(("start", "end"), [(1, 1), (1, 2), (2, 2), (None, 1)])
def test_a_file_that_is_not_utf8_is_refused_for_a_range_that_ends_before_the_bad_bytes(
    layout: Layout, filler: int, start: int | None, end: int
) -> None:
    folders = layout.folders(output_writable=False)
    (layout.target / "bad.txt").write_bytes(b"first\nsecond\n" + b"x" * filler + b"\n\xff\xfe\n")
    attachment = Attachment(path="/target/bad.txt", start_line=start, end_line=end)

    with pytest.raises(SandboxError, match="is not a UTF-8 text file"):
        attached_text(folders, [attachment])


BIG_FILE_LINES = 200_000
MEMORY_MARGIN = 2_000_000


def numbered_line(number: int) -> str:
    return f"{number:09d} " + "x" * 89 + "\n"


@pytest.fixture
def big_file(layout: Layout) -> Path:
    file = layout.target / "big.txt"
    file.write_text(
        "".join(numbered_line(number) for number in range(1, BIG_FILE_LINES + 1)),
        encoding="utf-8",
    )
    assert file.stat().st_size >= 10 * MEMORY_MARGIN
    return file


@pytest.mark.parametrize(("start", "end"), [(1, 1), (100_000, 100_001)])
def test_attaching_a_line_range_of_a_big_file_does_not_load_the_file(
    layout: Layout, big_file: Path, start: int, end: int
) -> None:
    folders = layout.folders(output_writable=False)
    attachment = Attachment(path="/target/big.txt", start_line=start, end_line=end)

    used, text = peak_of(lambda: attached_text(folders, [attachment]).text)

    wanted = "".join(numbered_line(number) for number in range(start, end + 1))
    assert (
        text
        == f'\n\n<attached path="/target/big.txt" lines="{start}-{end}">\n{wanted}\n</attached>'
    )
    assert used < MEMORY_MARGIN


def test_refusing_a_big_file_does_not_load_the_file(layout: Layout, big_file: Path) -> None:
    folders = layout.folders(output_writable=False)

    def refuse() -> pytest.ExceptionInfo[SandboxError]:
        with pytest.raises(SandboxError) as refused:
            attached_text(folders, [Attachment(path="/target/big.txt")])
        return refused

    used, refused = peak_of(refuse)

    assert "line range" in str(refused.value)
    assert used < MEMORY_MARGIN


CHUNK = EXCERPT_CHUNK_CHARACTERS
BREAKS = ["\n", "\r\n", "\r", "\x0c", "\u2028", "\x0b", "\x85", "\u2029", "\x1c", "\n"]
WORDS = "é日x😀 " * 12


def mixed_lines(size: int, *, final_break: bool) -> str:
    lines: list[str] = []
    length = 0
    number = 0
    while length < size:
        line = WORDS[: number % 37] + BREAKS[number % len(BREAKS)]
        lines.append(line)
        length += len(line)
        number += 1
    text = "".join(lines)
    return text if final_break else text.rstrip("\r\n\x0c\u2028\x0b\x85\u2029\x1c")


MIXED = mixed_lines(150_000, final_break=True)

FILES = {
    "mixed, ends with a break": MIXED,
    "mixed, no final break": mixed_lines(150_000, final_break=False),
    "crlf split by the chunk border": "a" * (CHUNK - 1) + "\r\n" + MIXED[:60_000],
    "crlf ends at the chunk border": "a" * (CHUNK - 2) + "\r\n" + MIXED[:60_000],
    "crlf starts after the chunk border": "a" * CHUNK + "\r\n" + MIXED[:60_000],
    "lone cr at the chunk border": "a" * (CHUNK - 1) + "\rb" + MIXED[:60_000],
    "lf at the chunk border": "a" * (CHUNK - 1) + "\n" + MIXED[:60_000],
    "form feed at the chunk border": "a" * (CHUNK - 1) + "\x0c" + MIXED[:60_000],
    "crlf split by the second border": "a" * (2 * CHUNK - 1) + "\r\n" + "tail\r\n" * 3,
    "line longer than a chunk": "x" * 100_000 + "\r\n" + MIXED[:40_000],
    "only line breaks": "\r\n" * (CHUNK // 2 + 3) + "\r",
}


def ranges_of(text: str) -> list[tuple[int | None, int | None]]:
    lines = text.splitlines(keepends=True)
    count = len(lines)
    around: set[int] = set()
    offset = 0
    for number, line in enumerate(lines, start=1):
        for border in (CHUNK, 2 * CHUNK):
            if offset < border <= offset + len(line):
                around.update({number - 1, number, number + 1})
        offset += len(line)
    found: list[tuple[int | None, int | None]] = [
        (None, None),
        (1, 1),
        (None, 2),
        (1, None),
        (count, count),
        (count, None),
        (max(count - 1, 1), None),
        (1, count),
    ]
    for number in sorted(around):
        if 1 <= number <= count:
            found += [(number, number), (number, None), (None, number), (number, count)]
    return list(dict.fromkeys(found))


@pytest.mark.parametrize("name", FILES)
def test_an_attached_range_is_the_same_text_as_cutting_the_file_with_splitlines(
    layout: Layout, name: str
) -> None:
    text = FILES[name]
    (layout.target / "mixed.txt").write_bytes(text.encode("utf-8"))
    folders = layout.folders(output_writable=False)
    lines = text.splitlines(keepends=True)

    for start, end in ranges_of(text):
        if start is None and end is None:
            expected = f'\n\n<attached path="/target/mixed.txt">\n{text}\n</attached>'
        else:
            first = 1 if start is None else start
            last = len(lines) if end is None else end
            wanted = "".join(lines[first - 1 : last])
            expected = (
                f'\n\n<attached path="/target/mixed.txt" lines="{first}-{last}">'
                f"\n{wanted}\n</attached>"
            )
        attachment = Attachment(path="/target/mixed.txt", start_line=start, end_line=end)

        assert attached_text(folders, [attachment]).text == expected, (start, end)


@pytest.mark.parametrize("name", ["mixed, ends with a break", "crlf split by the chunk border"])
@pytest.mark.parametrize("beyond", ["start", "zero"])
def test_a_range_that_starts_outside_the_file_is_refused_with_its_line_count(
    layout: Layout, name: str, beyond: str
) -> None:
    text = FILES[name]
    count = len(text.splitlines(keepends=True))
    (layout.target / "mixed.txt").write_bytes(text.encode("utf-8"))
    attachment = {
        "start": Attachment(path="/target/mixed.txt", start_line=count + 1),
        "zero": Attachment(path="/target/mixed.txt", start_line=0, end_line=2),
    }[beyond]

    with pytest.raises(SandboxError) as refused:
        attached_text(layout.folders(output_writable=False), [attachment])

    assert f"which has {count} lines" in str(refused.value)


def test_two_attachments_are_counted_together_against_the_cap(layout: Layout) -> None:
    folders = layout.folders(output_writable=False)
    (layout.target / "half.txt").write_text("x" * 110_000, encoding="utf-8")
    attachment = Attachment(path="/target/half.txt")

    assert len(attached_text(folders, [attachment]).text) < MAX_ATTACHED_CHARACTERS
    with pytest.raises(SandboxError, match="line range"):
        attached_text(folders, [attachment, attachment])


def test_a_range_that_ends_past_the_last_line_attaches_up_to_the_last_line(layout: Layout) -> None:
    (layout.target / "lines.txt").write_bytes(b"one\r\ntwo\nthree\r\nfour")
    folders = layout.folders(output_writable=False)

    middle = attached_text(
        folders, [Attachment(path="/target/lines.txt", start_line=2, end_line=100)]
    )
    head = attached_text(folders, [Attachment(path="/target/lines.txt", end_line=100)])
    exact = attached_text(folders, [Attachment(path="/target/lines.txt", start_line=4, end_line=4)])

    assert middle.text == (
        '\n\n<attached path="/target/lines.txt" lines="2-4">\ntwo\nthree\r\nfour\n</attached>'
    )
    assert middle.notes == ("attached lines 2-4 of '/target/lines.txt', which has 4 lines",)
    assert head.text == (
        '\n\n<attached path="/target/lines.txt" lines="1-4">'
        "\none\r\ntwo\nthree\r\nfour\n</attached>"
    )
    assert head.notes == ("attached lines 1-4 of '/target/lines.txt', which has 4 lines",)
    assert exact.text == '\n\n<attached path="/target/lines.txt" lines="4-4">\nfour\n</attached>'
    assert exact.notes == ()


def test_a_folder_attaches_the_list_of_its_entries(layout: Layout) -> None:
    (layout.target / "pkg" / "sub").mkdir(parents=True)
    (layout.target / "pkg" / "a.py").write_text("a = 1\n", encoding="utf-8")
    folders = layout.folders(output_writable=False)

    plain = attached_text(folders, [Attachment(path="/target/pkg")])
    ranged = attached_text(folders, [Attachment(path="/target/pkg", start_line=2, end_line=9)])
    root = attached_text(folders, [Attachment(path="/target")])

    note = (
        "'/target/pkg' is a folder, so the list of its entries was attached, "
        "not the text of its files"
    )
    assert plain.text == '\n\n<attached path="/target/pkg" folder>\na.py\nsub/\n</attached>'
    assert plain.notes == (note,)
    assert ranged == plain
    assert root.text == (
        f'\n\n<attached path="/target" folder>\n{folders.list_files("/target")}\n</attached>'
    )
    assert "app.py" in root.text


def test_a_file_and_a_folder_in_one_call_give_one_note_for_the_folder(layout: Layout) -> None:
    (layout.target / "pkg").mkdir()
    folders = layout.folders(output_writable=False)

    attached = attached_text(
        folders,
        [Attachment(path="/target/app.py"), Attachment(path="/target/pkg", end_line=3)],
    )

    assert attached.text == (
        "\n\n<attached path=\"/target/app.py\">\nquery = 'SELECT 1'\n\n</attached>"
        '\n\n<attached path="/target/pkg" folder>\n(empty directory)\n</attached>'
    )
    assert attached.notes == (
        "'/target/pkg' is a folder, so the list of its entries was attached, "
        "not the text of its files",
    )


def test_a_folder_that_leads_outside_the_folders_is_refused(layout: Layout) -> None:
    (layout.target / "link_dir_out").symlink_to(layout.outside / "sibling")
    folders = layout.folders(output_writable=False)

    for path in ["/target/link_dir_out", "/target/../outside/sibling", "/skills"]:
        with pytest.raises(SandboxError) as refused:
            attached_text(folders, [Attachment(path=path)])
        assert "keep.txt" not in str(refused.value)


def test_a_folder_list_counts_toward_the_cap(layout: Layout) -> None:
    folder = layout.target / "wide"
    folder.mkdir()
    for number in range(500):
        (folder / f"{'x' * 200}{number:03d}").write_text("", encoding="utf-8")
    folders = layout.folders(output_writable=False)
    attachment = Attachment(path="/target/wide")

    one = attached_text(folders, [attachment])

    assert 100_000 < len(one.text) < MAX_ATTACHED_CHARACTERS
    with pytest.raises(SandboxError, match=f"{MAX_ATTACHED_CHARACTERS:,}"):
        attached_text(folders, [attachment, attachment])


def test_a_folder_listing_with_a_name_that_is_not_utf8_is_refused(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    (layout.target / "pkg").mkdir()
    list_with_unencodable_name(monkeypatch, layout.target / "pkg")
    folders = layout.folders(output_writable=False)

    with pytest.raises(SandboxError) as refused:
        attached_text(folders, [Attachment(path="/target/pkg")])

    assert "'/target/pkg'" in str(refused.value)
    assert "not UTF-8" in str(refused.value)


def test_the_list_files_tool_escapes_a_name_that_is_not_utf8_and_says_so(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    (layout.target / "pkg").mkdir()
    list_with_unencodable_name(monkeypatch, layout.target / "pkg")
    tools = by_name(read_tools(layout.folders(output_writable=False)))

    listing = tools["list_files"].invoke({"path": "/target/pkg"})

    assert listing == "notes\\udcff.txt" + UNSENDABLE_MARK + "\n" + UNSENDABLE_NOTE
    listing.encode("utf-8")


def test_the_audit_tools_read_the_shown_spelling_of_a_name_that_is_not_utf8(
    layout: Layout,
) -> None:
    names = KoreanNames(layout.target)
    shown = f"/target/{names.folder_shown}/{names.file_shown}"
    tools = by_name(read_tools(layout.folders(output_writable=False)))

    reply = tools["read_file"].invoke({"path": shown})

    assert (
        reply
        == f"{shown} (3 lines)\n1: first\n2: SECRET_KEY = 'in a file with an EUC-KR name'\n3: last"
    )


@pytest.mark.parametrize("name", ["a" * 300, "a\x00b", "\\udcbc" * 43])
def test_the_audit_tools_reply_that_a_path_the_file_system_refuses_does_not_exist(
    layout: Layout, name: str
) -> None:
    tools = by_name(read_tools(layout.folders(output_writable=False)))
    written = f"/target/{name}"
    message = f"error: {written!r} does not exist"

    assert tools["list_files"].invoke({"path": written}) == message
    assert tools["read_file"].invoke({"path": written}) == message
    assert tools["grep"].invoke({"pattern": "x", "path": written}) == message


def test_the_error_reply_of_a_folder_tool_with_a_lone_surrogate_is_escaped_and_says_so(
    layout: Layout,
) -> None:
    tools = by_name(read_tools(layout.folders(output_writable=False)))

    reply = tools["grep"].invoke({"pattern": "[\udcff-a", "path": "/target"})

    assert reply == (
        "error: invalid regular expression: bad character range \\udcff-a at position 1"
        + UNSENDABLE_MARK
        + "\n"
        + UNSENDABLE_NOTE
    )
    reply.encode("utf-8")


def test_folder_listings_stop_at_the_cap_before_the_next_one_is_built(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = layout.target / "wide"
    folder.mkdir()
    for number in range(500):
        (folder / f"{'x' * 200}{number:03d}").write_text("", encoding="utf-8")
    folders = layout.folders(output_writable=False)
    read: list[Path] = []
    iterdir = Path.iterdir

    def counted(directory: Path) -> Iterator[Path]:
        read.append(directory)
        return iterdir(directory)

    monkeypatch.setattr(Path, "iterdir", counted)

    with pytest.raises(SandboxError, match=f"{MAX_ATTACHED_CHARACTERS:,}"):
        attached_text(folders, [Attachment(path="/target/wide")] * 100)

    assert len(read) == 2


def test_an_empty_file_attaches_for_a_range_that_starts_at_line_one(layout: Layout) -> None:
    (layout.target / "empty.py").write_bytes(b"")
    folders = layout.folders(output_writable=False)

    whole = attached_text(folders, [Attachment(path="/target/empty.py")])
    for end in (None, 1, 50):
        attached = attached_text(
            folders, [Attachment(path="/target/empty.py", start_line=1, end_line=end)]
        )
        assert (
            attached.text == whole.text == '\n\n<attached path="/target/empty.py">\n\n</attached>'
        )
        assert attached.notes == ("'/target/empty.py' is empty",)
    assert whole.notes == ()


@pytest.mark.parametrize("end", [None, 3])
def test_an_empty_file_is_refused_for_a_range_that_starts_after_line_one(
    layout: Layout, end: int | None
) -> None:
    (layout.target / "empty.py").write_bytes(b"")

    with pytest.raises(SandboxError, match="which has 0 lines"):
        attached_text(
            layout.folders(output_writable=False),
            [Attachment(path="/target/empty.py", start_line=2, end_line=end)],
        )
