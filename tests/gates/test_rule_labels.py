import pytest

from devgates.rule import RoundRule, parse_rule
from gates.test_rule_parse import block, problems_of


def bench_rule(label: str, apps: str, rounds: int, verb: str = "scan") -> str:
    command = "[bench, scan, '{app}']"
    if verb == "rerun":
        command = "[bench, rerun, '{app}', --label, old, --from, nodes]"
    runs = (
        '{"command": ' + command + f', "apps": {apps}, "rounds": {rounds}, "label": "{label}"' + "}"
    )
    return block(runs=runs)


@pytest.mark.parametrize("verb", ["scan", "rerun"])
@pytest.mark.parametrize(
    ("label", "apps", "rounds"),
    [("probe", "[vampi]", 2), ("probe-{round}", "[vampi, crm]", 1), ("probe-{app}", "[vampi]", 2)],
)
def test_two_bench_slots_with_one_label_are_a_problem_with_a_hint(
    label: str, apps: str, rounds: int, verb: str
) -> None:
    found = problems_of(bench_rule(label, apps, rounds, verb))

    assert any(
        "label" in sentence and "{round}" in sentence and "{app}" in sentence for sentence in found
    ), found


@pytest.mark.parametrize("verb", ["scan", "rerun"])
def test_a_label_that_differs_for_every_slot_is_accepted(verb: str) -> None:
    parsed = parse_rule(bench_rule("probe-{round}-{app}", "[vampi, crm]", 2, verb))

    assert isinstance(parsed, RoundRule)


def test_a_single_slot_may_have_a_plain_label() -> None:
    assert isinstance(parse_rule(bench_rule("probe", "[vampi]", 1)), RoundRule)
