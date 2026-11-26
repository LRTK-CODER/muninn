from muninn.core.audit import OpenFingerprint, OpenUnit, OpenWork
from muninn.flow.audit_work import (
    last_work_message,
    not_closed_problem,
    open_work_text,
    work_message,
)
from traced_memory import peak_of

FULL = OpenWork(
    missing=("architecture.md", "coverage units"),
    units=(
        OpenUnit(name="u-planned", status="planned", agent_id=None),
        OpenUnit(name="u-running", status="in_progress", agent_id="hunter-3"),
    ),
    fingerprints=(OpenFingerprint(fingerprint="fp-one", unit="u-cand"),),
)

LISTING = """\
- /output/architecture.md is missing.
- /output/coverage-ledger.json holds no coverage unit.

Units with no result (2):
- u-planned: planned
- u-running: in_progress, agent hunter-3

Fingerprints with no record in /output/findings.json (1):
- fp-one (unit u-cand)"""

RECONNAISSANCE = "- Do the skill's reconnaissance and write /output/architecture.md."
SEEDING = (
    "- Seed /output/coverage-ledger.json with the coverage units of the reconnaissance, as the "
    "skill says."
)
HUNTING = (
    "- Start a hunter sub-agent for each planned unit, or for closely related units, with "
    "spawn_subagent and an agent_id, and record each hunter's result in the ledger."
)
RECORDING = (
    "- Record the result of each in_progress unit's agent in the ledger. Where that agent gave "
    "no usable result, set the unit back to planned as the skill says and give it to a new "
    "hunter with a new agent_id."
)
VALIDATING = (
    "- Validate each fingerprint with no record as the skill's Phase 3 says: give the candidate "
    "to a "
    "fresh verifier sub-agent, then write its final record to /output/findings.json as "
    "needs_validation or rejected. No target code runs here, so no record is confirmed."
)
REPORTS = (
    "- Bring REPORT.md, FINDINGS-DETAIL.md and NEEDS-VALIDATION.md in /output in line with "
    "the final records and ledger, as the skill's Phase 6 says."
)
MISSING_REPORT_LINE = "- /output/REPORT.md is missing."
STALE_REPORT_LINE = (
    "- /output/REPORT.md was written before the records or the state of a unit last changed."
)
UNITS_REST = "every unit in /output/coverage-ledger.json whose status is planned or in_progress"
FINGERPRINTS_REST = (
    "every fingerprint in a unit's result_fingerprints with no record in /output/findings.json"
)
FINISHING = "- Finish again. muninn reads the output folder again after you stop."


def units(count: int) -> OpenWork:
    return OpenWork(
        missing=(),
        units=tuple(OpenUnit(name=f"u{n}", status="planned", agent_id=None) for n in range(count)),
        fingerprints=(),
    )


def fingerprints(count: int) -> OpenWork:
    return OpenWork(
        missing=(),
        units=(),
        fingerprints=tuple(OpenFingerprint(fingerprint=f"fp-{n}", unit="u") for n in range(count)),
    )


def test_the_work_message_lists_every_kind_and_gives_a_step_for_each() -> None:
    assert work_message(FULL, 1) == (
        "muninn read the output folder after you stopped, and the audit is not finished. This "
        f"work is still open:\n\n{LISTING}\n\nDo this:\n"
        f"{RECONNAISSANCE}\n{SEEDING}\n{HUNTING}\n{RECORDING}\n{VALIDATING}\n{REPORTS}\n{FINISHING}\n\n"
        "This is work round 1."
    )


def test_the_work_message_names_its_round() -> None:
    assert work_message(units(1), 7).endswith("\n\nThis is work round 7.")


def test_a_step_appears_only_for_the_kind_that_is_listed() -> None:
    only_architecture = OpenWork(missing=("architecture.md",), units=(), fingerprints=())
    only_units = OpenWork(missing=("coverage units",), units=(), fingerprints=())
    planned = units(1)
    started = OpenWork(
        missing=(),
        units=(OpenUnit(name="u", status="in_progress", agent_id="hunter-1"),),
        fingerprints=(),
    )
    steps = {
        "architecture": RECONNAISSANCE,
        "seeding": SEEDING,
        "hunting": HUNTING,
        "recording": RECORDING,
        "validating": VALIDATING,
    }

    def present(work: OpenWork) -> set[str]:
        message = work_message(work, 1)
        assert FINISHING in message
        return {name for name, step in steps.items() if step in message}

    assert present(only_architecture) == {"architecture"}
    assert present(only_units) == {"seeding"}
    assert present(planned) == {"hunting"}
    assert present(started) == {"recording"}
    assert present(fingerprints(1)) == {"validating"}


def test_the_reports_step_comes_with_a_unit_or_a_fingerprint_just_before_the_last_step() -> None:
    for work in (units(1), fingerprints(1), FULL):
        message = work_message(work, 1)

        assert f"{REPORTS}\n{FINISHING}\n\n" in message
        assert message.count(REPORTS) == 1


def test_the_listing_names_a_missing_report_after_the_other_missing_things() -> None:
    work = OpenWork(
        missing=("architecture.md", "coverage units", "REPORT.md"), units=(), fingerprints=()
    )

    message = work_message(work, 1)

    assert (
        "- /output/architecture.md is missing.\n"
        "- /output/coverage-ledger.json holds no coverage unit.\n"
        f"{MISSING_REPORT_LINE}\n\nDo this:\n"
    ) in message
    assert STALE_REPORT_LINE not in message


def test_the_listing_names_a_stale_report_in_the_block_of_missing_things() -> None:
    work = OpenWork(missing=("architecture.md",), units=(), fingerprints=(), stale_report=True)

    message = work_message(work, 1)

    assert (f"- /output/architecture.md is missing.\n{STALE_REPORT_LINE}\n\nDo this:\n") in message
    assert MISSING_REPORT_LINE not in message


def test_the_stale_report_line_comes_before_the_lists_of_units_and_fingerprints() -> None:
    work = OpenWork(
        missing=(),
        units=units(1).units,
        fingerprints=fingerprints(1).fingerprints,
        stale_report=True,
    )

    message = work_message(work, 1)

    assert f"{STALE_REPORT_LINE}\n\nUnits with no result (1):" in message


def test_the_reports_step_comes_with_a_missing_report_alone() -> None:
    message = work_message(OpenWork(("REPORT.md",), (), ()), 1)

    assert f"{REPORTS}\n{FINISHING}\n\n" in message
    assert message.count(REPORTS) == 1
    for step in (RECONNAISSANCE, SEEDING, HUNTING, RECORDING, VALIDATING):
        assert step not in message


def test_the_reports_step_comes_with_a_stale_report_alone() -> None:
    message = work_message(OpenWork((), (), (), stale_report=True), 1)

    assert f"{REPORTS}\n{FINISHING}\n\n" in message
    assert message.count(REPORTS) == 1
    for step in (RECONNAISSANCE, SEEDING, HUNTING, RECORDING, VALIDATING):
        assert step not in message


def test_the_reports_step_is_left_out_when_only_a_missing_architecture_is_listed() -> None:
    message = work_message(OpenWork(missing=("architecture.md",), units=(), fingerprints=()), 1)

    assert "REPORT.md" not in message
    assert FINISHING in message


def test_the_reports_step_comes_with_a_ledger_that_has_no_unit() -> None:
    for missing in (("coverage units",), ("architecture.md", "coverage units")):
        message = work_message(OpenWork(missing=missing, units=(), fingerprints=()), 1)

        assert f"{SEEDING}\n{REPORTS}\n{FINISHING}\n\n" in message
        assert message.count(REPORTS) == 1


def test_a_part_that_does_not_apply_is_left_out_of_the_message() -> None:
    message = work_message(fingerprints(1), 1)

    assert "Units with no result" not in message
    assert "is missing." not in message
    assert "holds no coverage unit" not in message
    assert "Fingerprints with no record in /output/findings.json (1):\n- fp-0 (unit u)" in message


def test_an_in_progress_unit_without_an_agent_is_listed_without_one() -> None:
    work = OpenWork(
        missing=(),
        units=(OpenUnit(name="u", status="in_progress", agent_id=None),),
        fingerprints=(),
    )

    assert "- u: in_progress\n" in work_message(work, 1)


def test_a_list_of_twenty_entries_is_shown_whole() -> None:
    message = work_message(units(20), 1)

    assert "Units with no result (20):" in message
    assert "- u19: planned" in message
    assert "- and" not in message


def test_a_list_of_more_than_twenty_entries_shows_twenty_and_the_rest_as_a_count() -> None:
    message = work_message(units(21), 1)

    assert "Units with no result (21):" in message
    assert "- u19: planned" in message
    assert "- u20: planned" not in message
    assert f"- and 1 more: {UNITS_REST}" in message

    many = work_message(fingerprints(45), 1)
    assert "Fingerprints with no record in /output/findings.json (45):" in many
    assert "- fp-19 (unit u)" in many
    assert "- fp-20 (unit u)" not in many
    assert f"- and 25 more: {FINGERPRINTS_REST}" in many


def test_a_list_of_twenty_five_entries_names_the_rest_in_its_last_line() -> None:
    message = work_message(units(25), 1)

    assert "Units with no result (25):" in message
    assert f"- u19: planned\n- and 5 more: {UNITS_REST}\n\n" in message

    many = work_message(fingerprints(25), 1)
    assert "Fingerprints with no record in /output/findings.json (25):" in many
    assert f"- fp-19 (unit u)\n- and 5 more: {FINGERPRINTS_REST}\n\n" in many


def test_each_of_the_two_lists_has_its_own_cap() -> None:
    work = OpenWork(
        missing=(),
        units=units(30).units,
        fingerprints=fingerprints(22).fingerprints,
    )

    message = work_message(work, 1)

    assert f"- and 10 more: {UNITS_REST}" in message
    assert f"- and 2 more: {FINGERPRINTS_REST}" in message
    assert message.count("- u") == 20


def test_the_last_message_gives_the_listing_and_tells_the_agent_to_end_as_incomplete() -> None:
    assert last_work_message(FULL, 2) == (
        "muninn read the output folder after you stopped, and after 2 work rounds this work is "
        f"still open:\n\n{LISTING}\n\n"
        "Set run_status in /output/run-metadata.json to incomplete with the incomplete_reason "
        "open_work_not_closed, name the work that is still open at the top of the report, "
        "then finish. muninn checks the output folder again after you stop."
    )


def test_the_last_message_counts_its_rounds() -> None:
    assert "after 10 work rounds this work" in last_work_message(units(1), 10)


def test_the_open_work_reads_as_counts_and_missing_things() -> None:
    assert open_work_text(units(1)) == "1 unit with no result"
    assert open_work_text(OpenWork((), units(6).units, fingerprints(10).fingerprints)) == (
        "6 units with no result and 10 fingerprints with no record"
    )
    assert open_work_text(FULL) == (
        "no architecture.md, no coverage unit, 2 units with no result and "
        "1 fingerprint with no record"
    )
    assert open_work_text(OpenWork(("architecture.md",), (), ())) == "no architecture.md"
    assert open_work_text(OpenWork(("REPORT.md",), (), ())) == "no REPORT.md"
    assert open_work_text(OpenWork((), (), (), stale_report=True)) == (
        "a REPORT.md older than the records"
    )
    assert open_work_text(OpenWork((), units(2).units, (), stale_report=True)) == (
        "2 units with no result and a REPORT.md older than the records"
    )
    assert (
        open_work_text(OpenWork(("architecture.md", "coverage units", "REPORT.md"), (), ()))
        == "no architecture.md, no coverage unit and no REPORT.md"
    )


def test_the_last_message_lists_a_stale_report() -> None:
    message = last_work_message(OpenWork((), (), (), stale_report=True), 2)

    assert f"still open:\n\n{STALE_REPORT_LINE}\n\nSet run_status" in message


def test_the_node_error_names_a_stale_report_that_stayed_open() -> None:
    work = OpenWork((), (), (), stale_report=True)

    assert not_closed_problem(work, 3) == (
        "after 3 work rounds the output folder still showed a REPORT.md older than the records, "
        "and the run did not end as incomplete with the reason open_work_not_closed."
    )


def test_the_node_error_for_work_that_stayed_open() -> None:
    work = OpenWork((), units(6).units, fingerprints(10).fingerprints)

    assert not_closed_problem(work, 2) == (
        "after 2 work rounds the output folder still showed 6 units with no result and "
        "10 fingerprints with no record, and the run did not end as incomplete with the reason "
        "open_work_not_closed."
    )


def test_a_message_for_a_hundred_thousand_open_items_is_built_from_the_first_twenty() -> None:
    name = "n" * 300
    many = OpenWork(
        missing=(),
        units=tuple(OpenUnit(name=name, status="planned", agent_id=None) for _ in range(100_000)),
        fingerprints=tuple(
            OpenFingerprint(fingerprint=f"fp-{n}", unit=name) for n in range(100_000)
        ),
    )

    peak, message = peak_of(lambda: work_message(many, 1))

    assert "Units with no result (100000):" in message
    assert "Fingerprints with no record in /output/findings.json (100000):" in message
    assert "- and 99980 more" in message
    assert len(message) < 20_000
    assert peak < 1024 * 1024


def test_with_muninn_keeping_the_ledger_the_step_for_an_unrecorded_fingerprint_names_the_tool() -> (
    None
):
    kept = work_message(FULL, 1, muninn_keeps_ledger=True)
    agent = work_message(FULL, 1)

    assert "verify_candidates" in kept
    assert "verify_candidates" not in agent
    assert VALIDATING in agent
    assert VALIDATING not in kept
    assert kept.replace("verify_candidates", "") != agent
    for step in (RECONNAISSANCE, SEEDING, HUNTING, RECORDING, REPORTS, FINISHING):
        assert step in kept


def test_the_other_steps_are_the_same_whoever_keeps_the_ledger() -> None:
    planned = units(1)

    assert work_message(planned, 3, muninn_keeps_ledger=True) == work_message(planned, 3)
