import json
import textwrap

import pytest
import yaml

from devgates.rule import Line, Problems, RoundRule, parse_rule

EXAMPLE = textwrap.dedent(
    """
    # Rule of the round

    Some words around the block.

    ```round
    round: issue-306-hunters-api
    issue: 306
    runs:
      command: [run, start, "{app}", --flow, flows/audit-openai.yaml, --budget, "1"]
      apps: [vampi, crm-saas]
      rounds: 3
      parallel: 3
    ceiling_usd: 9
    reader:
      script: .audit/issue-306/read.py
      also: [.audit/issue-306/baseline-run-ids.txt]
    baseline_runs: .audit/issue-306/baseline-run-ids.txt
    pass:
      - [paired_f3_delta, ">", 0.05]
    fail:
      - [paired_f3_delta, "<", -0.05]
    floors:
      - [f3_delta, ">", -0.10]
    act:
      pass: Claude merges the pull request of the branch.
      fail: The change is not merged. Claude reports on the issue.
      none: The change is not merged. Claude reports on the issue.
    merge_gate:
      branch: feat/audit-hunters-at-once
    ```
    """
)


def block(**changes: str | None) -> str:
    """The example with a top-level key of the block replaced, or dropped when given None."""
    lines = EXAMPLE.split("```round\n")[1].split("```")[0]
    data = yaml.safe_load(lines)
    for key, value in changes.items():
        if value is None:
            data.pop(key)
        else:
            data[key] = yaml.safe_load(value)
    return "```round\n" + yaml.safe_dump(data) + "```\n"


def problems_of(text: str) -> tuple[str, ...]:
    parsed = parse_rule(text)
    assert isinstance(parsed, Problems), f"expected problems, got a rule: {parsed}"
    return parsed.sentences


def test_the_example_of_the_design_parses() -> None:
    parsed = parse_rule(EXAMPLE)

    assert isinstance(parsed, RoundRule)
    assert parsed.name == "issue-306-hunters-api"
    assert parsed.issue == 306
    assert parsed.command == (
        "run",
        "start",
        "{app}",
        "--flow",
        "flows/audit-openai.yaml",
        "--budget",
        "1",
    )
    assert parsed.apps == ("vampi", "crm-saas")
    assert (parsed.rounds, parsed.parallel, parsed.ceiling_usd) == (3, 3, 9.0)
    assert parsed.reader_script == ".audit/issue-306/read.py"
    assert parsed.pass_lines == (Line("paired_f3_delta", ">", 0.05),)
    assert parsed.fail_lines == (Line("paired_f3_delta", "<", -0.05),)
    assert parsed.floors == (Line("f3_delta", ">", -0.10),)
    assert parsed.act.on_pass == "Claude merges the pull request of the branch."
    assert parsed.merge_branch == "feat/audit-hunters-at-once"


def test_a_rule_survives_being_written_out_and_read_again() -> None:
    parsed = parse_rule(EXAMPLE)
    assert isinstance(parsed, RoundRule)

    again = parse_rule("```round\n" + parsed.to_yaml() + "```\n")

    assert again == parsed


def test_text_without_a_round_block_is_a_problem() -> None:
    assert any("no ```round block" in sentence for sentence in problems_of("just words"))


def test_two_round_blocks_are_a_problem() -> None:
    text = EXAMPLE + EXAMPLE
    assert any("more than one" in sentence for sentence in problems_of(text))


def test_a_block_that_is_not_yaml_is_a_problem() -> None:
    assert any("not valid YAML" in sentence for sentence in problems_of("```round\n[unclosed\n```"))


def test_an_operator_other_than_greater_or_less_is_a_problem_that_names_the_field() -> None:
    text = block(**{"pass": '[[f3, ">=", 0.1]]'})
    assert any("pass line 1" in s and "'>='" in s for s in problems_of(text))


def test_a_line_that_is_not_metric_operator_number_is_a_problem() -> None:
    text = block(fail='[[f3, "<"]]')
    assert any("fail line 1" in s for s in problems_of(text))


def test_a_line_whose_number_is_text_is_a_problem() -> None:
    text = block(floors='[[f3, ">", "high"]]')
    assert any("floors line 1" in s and "number" in s for s in problems_of(text))


def test_without_floors_and_without_a_reason_for_none_the_rule_is_a_problem() -> None:
    text = block(floors=None)
    assert any("floors" in s and "no_floor" in s for s in problems_of(text))


def test_no_floor_with_a_reason_replaces_floors() -> None:
    parsed = parse_rule(block(floors=None, no_floor="there is one app"))

    assert isinstance(parsed, RoundRule)
    assert parsed.floors == ()
    assert parsed.no_floor == "there is one app"


@pytest.mark.parametrize("missing", ["pass", "fail", "none"])
def test_each_act_line_must_be_there(missing: str) -> None:
    acts = {"pass": "merge", "fail": "report", "none": "report"}
    acts.pop(missing)
    text = block(act=json.dumps(acts))
    assert any(f"act.{missing}" in s for s in problems_of(text))


@pytest.mark.parametrize("ceiling", ["0", "-3", "high"])
def test_a_ceiling_that_is_not_above_zero_is_a_problem(ceiling: str) -> None:
    assert any("ceiling_usd" in s for s in problems_of(block(ceiling_usd=ceiling)))


def test_an_empty_pass_list_is_a_rule_that_decides_nothing() -> None:
    parsed = parse_rule(block(**{"pass": "[]"}))

    assert isinstance(parsed, RoundRule)
    assert parsed.pass_lines == ()


@pytest.mark.parametrize(
    "command",
    [
        "[run, start, '{app}', --flow, audit]",
        "[run, resume, abc]",
        "[run, rerun, abc, --from, audit]",
        "[node, chat, abc, audit, hello]",
    ],
)
def test_a_command_that_spends_without_a_budget_is_a_problem(command: str) -> None:
    text = block(runs='{"command": ' + command + ', "apps": [vampi]}')
    assert any("--budget" in s for s in problems_of(text))


def test_a_budget_that_is_not_a_number_is_a_problem() -> None:
    text = block(runs='{"command": [run, start, x, --budget, lots]}')
    assert any("--budget" in s and "number" in s for s in problems_of(text))


@pytest.mark.parametrize("verb", ["scan", "rerun"])
def test_a_bench_command_without_a_label_is_a_problem(verb: str) -> None:
    text = block(runs='{"command": [bench, ' + verb + ', "{app}"], "apps": [vampi]}')
    assert any("runs.label" in s for s in problems_of(text))


def test_a_bench_command_with_a_label_may_use_the_round_in_it() -> None:
    text = block(runs='{"command": [bench, scan, "{app}"], "apps": [vampi], "label": "x-{round}"}')

    parsed = parse_rule(text)

    assert isinstance(parsed, RoundRule)
    assert parsed.label == "x-{round}"


def test_a_bench_command_whose_label_option_differs_from_runs_label_is_a_problem() -> None:
    runs = '{"command": [bench, scan, --label, other], "label": "x-{round}"}'
    assert any("--label" in s for s in problems_of(block(runs=runs)))


def test_an_app_slot_in_a_command_needs_apps() -> None:
    text = block(runs='{"command": [run, start, "{app}", --budget, "1"]}')
    assert any("{app}" in s and "apps" in s for s in problems_of(text))


def test_apps_that_the_command_never_uses_are_a_problem() -> None:
    text = block(runs='{"command": [run, start, vampi, --budget, "1"], "apps": [vampi]}')
    assert any("apps" in s and "{app}" in s for s in problems_of(text))


def test_a_placeholder_other_than_app_and_round_is_a_problem() -> None:
    text = block(runs='{"command": [run, start, "{project}", --budget, "1"]}')
    assert any("{project}" in s for s in problems_of(text))


def test_a_round_name_that_is_not_a_plain_file_name_is_a_problem() -> None:
    assert any("round:" in s for s in problems_of(block(round="../up")))


def test_every_problem_is_reported_in_one_go() -> None:
    text = block(ceiling_usd="0", floors=None, act="{}")

    assert len(problems_of(text)) >= 3
