from devgates.round_model import make_slots
from devgates.rule import RoundRule, parse_rule
from gates.test_rule_parse import block, problems_of

RERUN = "[bench, rerun, '{app}', --label, old-scan, --from, nodes]"


def rule_text(command: str = RERUN, label: str = "probe-{round}") -> str:
    return block(runs='{"command": ' + command + ', "apps": [vampi], "label": "' + label + '"}')


def test_the_source_label_of_a_bench_rerun_is_not_the_label_of_the_round() -> None:
    assert isinstance(parse_rule(rule_text()), RoundRule)


def test_the_label_of_the_round_goes_to_as_and_the_source_label_stays() -> None:
    parsed = parse_rule(rule_text(label="probe-{round}"))
    assert isinstance(parsed, RoundRule)

    slot = make_slots(parsed)[0]

    assert slot.arguments == (
        "bench",
        "rerun",
        "vampi",
        "--label",
        "old-scan",
        "--from",
        "nodes",
        "--as",
        "probe-1",
    )
    assert slot.label == "probe-1"


def test_an_as_in_the_command_that_differs_from_the_label_of_the_round_is_a_problem() -> None:
    command = "[bench, rerun, '{app}', --label, old-scan, --from, nodes, --as, other]"

    found = problems_of(rule_text(command))

    assert any("--as" in sentence and "runs.label" in sentence for sentence in found), found


def test_an_as_in_the_command_that_equals_the_label_of_the_round_is_kept_once() -> None:
    command = "[bench, rerun, '{app}', --label, old-scan, --from, nodes, --as, 'probe-{round}']"
    parsed = parse_rule(rule_text(command))
    assert isinstance(parsed, RoundRule)

    assert make_slots(parsed)[0].arguments.count("--as") == 1


def test_a_bench_scan_still_takes_the_label_of_the_round_as_its_label() -> None:
    command = "[bench, scan, '{app}']"
    parsed = parse_rule(rule_text(command))
    assert isinstance(parsed, RoundRule)

    assert make_slots(parsed)[0].arguments == ("bench", "scan", "vampi", "--label", "probe-1")
