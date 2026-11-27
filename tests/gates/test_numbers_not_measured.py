import pytest

from devgates.numbers import measured


def texts(text: str) -> list[str]:
    return [number.text for number in measured(text)]


@pytest.mark.parametrize(
    "text",
    [
        "Codex 0.167.0 refuses nothing",
        "the PATH codex is v0.147.0",
        "Superpowers 7.0.2 is off",
        "release 1.2.3.4 of the tool",
        "host 127.0.0.1 only",
        "built with 0.167.0-alpha.1",
        "(0.167.0)",
        "codex 0.167.0.",
    ],
)
def test_a_version_is_not_a_measured_number(text: str) -> None:
    assert texts(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "On 2026-11-27 the cap was set",
        "stopped at 05:12:16Z",
        "started 2026-11-27T05:12:16.123Z",
        "reset at 11-30 16:29",
        "at 10:40 the run ended",
        "took 1:23.4 minutes",
        "at 17:30 KST",
    ],
)
def test_a_date_or_a_time_is_not_a_measured_number(text: str) -> None:
    assert texts(text) == []


def test_a_run_id_is_not_a_measured_number() -> None:
    assert texts("run 20261127-051219-0350 stopped") == []
    assert texts("runs 20261127-051219-0350 and 20261127-052000-0001") == []


def test_a_number_after_a_hash_sign_and_a_commit_hash_are_not_measured_numbers() -> None:
    assert texts("see #313 and #306, Closes #315") == []
    assert texts("commit c1c8a8c and 20c1614 and bf31267") == []
    assert texts("commit 5e33e8f4b0a1c2d3e4f5a6b7c8d9e0f1a2b3c4d5") == []


def test_a_bare_integer_is_not_a_measured_number() -> None:
    assert texts("27 runs, 3420 passed, 9 apps, max_subagents: 8") == []
    assert texts("n169-base and api6-base on 247 answers") == []


@pytest.mark.parametrize(
    "text",
    [
        "https://github.com/LRTK-CODER/muninn/issues/315",
        "see https://github.com/o/r/pull/312#issuecomment-4567890123",
        "https://example.com/a/0.5/b?x=1.5&y=3/4",
        "(https://example.com/v1.5/docs)",
    ],
)
def test_a_number_inside_a_url_is_not_a_measured_number(text: str) -> None:
    assert texts(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "docs/history/2026-11-audit-status-1127b.md",
        "read .audit/gates-1127/briefs/post.md first",
        "/Users/lrtk/.audit/round-0.5/out.txt",
        "see `src/muninn/flows/audit/v1.2/x`",
        "benchmarks.audit and benchmarks/audit/score.py",
        "~/.muninn/auth/api.json",
        "../tests/data/run-0.5/notes",
        "flow-hashes-main-20c1614.txt",
        "result-0.5.json",
        "README-2.5.md",
        "(see .audit/retro-1127/flow-hashes-main-20c1614.txt)",
        "scores/f3-0.221.tsv",
    ],
)
def test_a_number_inside_a_file_path_or_a_file_name_is_not_a_measured_number(text: str) -> None:
    assert texts(text) == []


def test_a_number_next_to_a_path_is_still_found() -> None:
    assert texts("src/muninn/x.py scored 0.221") == ["0.221"]
    assert texts("0.221 in .audit/out/read.txt, $8.45 in notes.md") == ["0.221", "$8.45"]


def test_a_ratio_is_not_mistaken_for_a_path() -> None:
    assert texts("found 51/247 of them") == ["51/247"]
    assert texts("0.221/0.5") == ["0.221", "0.5"]
    assert texts("F3/0.221") == ["0.221"]


@pytest.mark.parametrize(
    "text",
    [
        "the model is gpt-6.2-sol",
        "codex:gpt-6-luna and openai:gpt-5.6-luna",
        "claude-opus-4.1 reviewed it",
        "gemini-2.5-pro",
    ],
)
def test_a_model_name_is_not_a_measured_number(text: str) -> None:
    assert texts(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "CVSS 3.1 and 4.0",
        "scored with CVSS 3.1, 4.0",
        "CVSS:3.1/AV:N/AC:L/PR:N",
        "CVSS 3.1/4.0",
        "Python 3.12 is used",
        "section 4.3 says so",
        "see Section 5.2 and step 3.1",
        "design §4.3",
        "4.3절을 본다",
    ],
)
def test_a_name_of_a_version_or_a_section_is_not_a_measured_number(text: str) -> None:
    assert texts(text) == []


def test_a_cvss_score_is_still_a_measured_number() -> None:
    assert texts("CVSS 9.8 is critical") == ["9.8"]


def test_the_score_next_to_things_that_are_not_numbers_is_found_once() -> None:
    line = "On 2026-11-27 at 10:40, run 20261127-051219-0350 on gpt-6.2-sol: F3 0.221 (#304)"

    assert texts(line) == ["0.221"]
