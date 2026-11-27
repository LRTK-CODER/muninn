import yaml

from devgates.rule import RoundRule, parse_rule
from gates.test_rule_parse import EXAMPLE, problems_of


def with_runs(**changes: object) -> str:
    data = yaml.safe_load(EXAMPLE.split("```round\n")[1].split("```")[0])
    data["runs"].update(changes)
    return "```round\n" + yaml.safe_dump(data) + "```\n"


def test_a_rule_without_may_fail_allows_no_missing_slot() -> None:
    parsed = parse_rule(EXAMPLE)

    assert isinstance(parsed, RoundRule)
    assert parsed.may_fail == 0


def test_may_fail_is_the_number_of_slots_the_rule_allows_to_be_missing() -> None:
    parsed = parse_rule(with_runs(may_fail=2))

    assert isinstance(parsed, RoundRule)
    assert parsed.may_fail == 2


def test_a_rule_with_may_fail_survives_being_written_out_and_read_again() -> None:
    parsed = parse_rule(with_runs(may_fail=2))
    assert isinstance(parsed, RoundRule)

    assert parse_rule("```round\n" + parsed.to_yaml() + "```\n") == parsed


def test_may_fail_of_zero_is_allowed() -> None:
    assert isinstance(parse_rule(with_runs(may_fail=0)), RoundRule)


def test_may_fail_that_is_not_a_whole_number_of_zero_or_more_is_a_problem() -> None:
    for bad in (-1, 1.5, "one", True):
        found = problems_of(with_runs(may_fail=bad))
        assert any("runs.may_fail" in sentence for sentence in found), bad
