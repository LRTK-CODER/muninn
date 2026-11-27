import pytest

from devgates.rule import RoundRule, parse_rule
from gates.test_rule_parse import block, problems_of


def runs_text(command: str, label: str | None = None) -> str:
    extra = f', "label": {label}' if label else ""
    return '{"command": ' + command + extra + "}"


@pytest.mark.parametrize(
    ("option", "command", "label"),
    [
        ("--budget", "[run, start, x, --budget, '1', --budget, '2']", None),
        ("--budget", "[run, start, x, --budget=1, --budget, '2']", None),
        ("--flow", "[run, start, x, --flow, a, --flow, b, --budget, '1']", None),
        ("--label", "[bench, scan, --label, a, --label, a, --flow, b]", "a"),
        ("--as", "[bench, rerun, --label, o, --from, n, --as, a, --as, a]", "a"),
    ],
)
def test_an_option_that_muninn_reads_once_may_not_be_given_twice(
    option: str, command: str, label: str | None
) -> None:
    found = problems_of(block(runs=runs_text(command, label)))

    assert any(option in sentence and "more than once" in sentence for sentence in found), found


def test_an_option_given_once_is_not_a_problem() -> None:
    command = "[run, start, x, --flow, a, --budget, '1']"

    assert isinstance(parse_rule(block(runs=runs_text(command))), RoundRule)
