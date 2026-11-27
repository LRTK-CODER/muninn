import re
from dataclasses import dataclass
from typing import Any, Literal

import yaml

Operator = Literal[">", "<"]

BLOCK = re.compile(r"^```round[ \t]*\n(.*?)^```[ \t]*$", re.MULTILINE | re.DOTALL)
PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SPENDING_COMMANDS = {("run", "start"), ("run", "resume"), ("run", "rerun"), ("node", "chat")}
BENCH_COMMANDS = {("bench", "scan"), ("bench", "rerun")}
READ_ONCE_OPTIONS = ("--budget", "--flow", "--label", "--as")


@dataclass(frozen=True, slots=True)
class Line:
    """One line of a rule: `metric operator value`. A value equal to the line holds for neither."""

    metric: str
    operator: Operator
    value: float

    def holds(self, measured: float) -> bool:
        return measured > self.value if self.operator == ">" else measured < self.value

    def is_broken_by(self, measured: float) -> bool:
        """For a floor: the value is on the wrong side of the line, not on it."""
        return measured < self.value if self.operator == ">" else measured > self.value

    def text(self) -> str:
        return f"{self.metric} {self.operator} {self.value}"


@dataclass(frozen=True, slots=True)
class Act:
    on_pass: str
    on_fail: str
    on_none: str


@dataclass(frozen=True, slots=True)
class RoundRule:
    name: str
    issue: int
    command: tuple[str, ...]
    apps: tuple[str, ...] | None
    rounds: int
    parallel: int
    label: str | None
    ceiling_usd: float
    reader_script: str
    reader_also: tuple[str, ...]
    baseline_runs: str | None
    pass_lines: tuple[Line, ...]
    fail_lines: tuple[Line, ...]
    floors: tuple[Line, ...]
    no_floor: str | None
    act: Act
    merge_branch: str | None
    may_fail: int = 0

    def to_yaml(self) -> str:
        """The block of the rule, so that parsing it gives this rule back."""
        runs: dict[str, Any] = {
            "command": list(self.command),
            "rounds": self.rounds,
            "parallel": self.parallel,
        }
        if self.apps is not None:
            runs["apps"] = list(self.apps)
        if self.label is not None:
            runs["label"] = self.label
        if self.may_fail:
            runs["may_fail"] = self.may_fail
        data: dict[str, Any] = {
            "round": self.name,
            "issue": self.issue,
            "runs": runs,
            "ceiling_usd": self.ceiling_usd,
            "reader": {"script": self.reader_script, "also": list(self.reader_also)},
            "pass": [_line_data(line) for line in self.pass_lines],
            "fail": [_line_data(line) for line in self.fail_lines],
            "floors": [_line_data(line) for line in self.floors],
            "act": {"pass": self.act.on_pass, "fail": self.act.on_fail, "none": self.act.on_none},
        }
        if self.baseline_runs is not None:
            data["baseline_runs"] = self.baseline_runs
        if self.no_floor is not None:
            data["no_floor"] = self.no_floor
        if self.merge_branch is not None:
            data["merge_gate"] = {"branch": self.merge_branch}
        return yaml.safe_dump(data, sort_keys=False)


@dataclass(frozen=True, slots=True)
class Problems:
    sentences: tuple[str, ...]


def _line_data(line: Line) -> list[object]:
    return [line.metric, line.operator, line.value]


def parse_rule(text: str) -> RoundRule | Problems:
    """Read the ```round block of a rule file. Every problem is a sentence that names the field."""
    blocks = BLOCK.findall(text)
    if not blocks:
        return Problems(("The rule file has no ```round block.",))
    if len(blocks) > 1:
        return Problems(("The rule file has more than one ```round block.",))
    try:
        data = yaml.safe_load(blocks[0])
    except yaml.YAMLError as error:
        return Problems((f"The ```round block is not valid YAML: {error}",))
    if not isinstance(data, dict):
        return Problems(("The ```round block must be a mapping of fields.",))
    return rule_from_data(data)


def rule_from_data(data: dict[str, Any]) -> RoundRule | Problems:
    return _Reader(data).rule()


class _Reader:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data
        self.problems: list[str] = []

    def rule(self) -> RoundRule | Problems:
        data = self.data
        name = self._name(data.get("round"))
        issue = self._positive_int(data.get("issue"), "issue")
        runs = data.get("runs")
        if not isinstance(runs, dict):
            self.problems.append("runs must be a mapping with a command.")
            runs = {}
        command = self._command(runs.get("command"))
        apps = self._apps(runs.get("apps"))
        rounds = self._positive_int(runs.get("rounds", 1), "runs.rounds")
        parallel = self._positive_int(runs.get("parallel", 1), "runs.parallel")
        label = self._optional_text(runs.get("label"), "runs.label")
        may_fail = self._may_fail(runs.get("may_fail", 0))
        self._check_command(command, apps, label)
        self._check_distinct_labels(command, apps, rounds or 1, label)
        ceiling = self._ceiling(data.get("ceiling_usd"))
        script, also = self._reader(data.get("reader"))
        baseline = self._optional_text(data.get("baseline_runs"), "baseline_runs")
        pass_lines = self._lines(data.get("pass", []), "pass")
        fail_lines = self._lines(data.get("fail", []), "fail")
        floors = self._lines(data.get("floors", []), "floors")
        no_floor = self._optional_text(data.get("no_floor"), "no_floor")
        if not floors and not no_floor:
            self.problems.append(
                "floors must hold at least one line, or no_floor must say why no app has a floor."
            )
        act = self._act(data.get("act"))
        merge_branch = self._merge_branch(data.get("merge_gate"))
        if self.problems or issue is None or ceiling is None or act is None:
            return Problems(tuple(self.problems))
        return RoundRule(
            name=name,
            issue=issue,
            command=command,
            apps=apps,
            rounds=rounds or 1,
            parallel=parallel or 1,
            label=label,
            ceiling_usd=ceiling,
            reader_script=script,
            reader_also=also,
            baseline_runs=baseline,
            pass_lines=pass_lines,
            fail_lines=fail_lines,
            floors=floors,
            no_floor=no_floor,
            act=act,
            merge_branch=merge_branch,
            may_fail=may_fail,
        )

    def _name(self, value: object) -> str:
        if isinstance(value, str) and NAME.fullmatch(value):
            return value
        self.problems.append(
            "round: must be a plain file name of letters, digits, '.', '_' and '-'."
        )
        return ""

    def _positive_int(self, value: object, field: str) -> int | None:
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
        self.problems.append(f"{field} must be a whole number above 0.")
        return None

    def _may_fail(self, value: object) -> int:
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
        self.problems.append("runs.may_fail must be a whole number of 0 or more.")
        return 0

    def _optional_text(self, value: object, field: str) -> str | None:
        if value is None:
            return None
        if isinstance(value, str) and value.strip():
            return value
        self.problems.append(f"{field} must be text.")
        return None

    def _command(self, value: object) -> tuple[str, ...]:
        if not isinstance(value, list) or not value:
            self.problems.append("runs.command must be a non-empty list of arguments for muninn.")
            return ()
        arguments: list[str] = []
        for item in value:
            if isinstance(item, bool) or not isinstance(item, str | int | float):
                self.problems.append(f"runs.command holds {item!r}, which is not an argument.")
                return ()
            arguments.append(str(item))
        return tuple(arguments)

    def _apps(self, value: object) -> tuple[str, ...] | None:
        if value is None:
            return None
        if (
            not isinstance(value, list)
            or not value
            or not all(isinstance(app, str) and app for app in value)
        ):
            self.problems.append("runs.apps must be a non-empty list of names.")
            return None
        if len(set(value)) != len(value):
            self.problems.append("runs.apps names an app twice.")
        return tuple(value)

    def _check_command(
        self, command: tuple[str, ...], apps: tuple[str, ...] | None, label: str | None
    ) -> None:
        if not command:
            return
        used = set(PLACEHOLDER.findall(" ".join(command) + " " + (label or "")))
        for placeholder in sorted(used - {"app", "round"}):
            self.problems.append(
                f"runs.command uses {{{placeholder}}}; only {{app}} and {{round}} are filled in."
            )
        in_command = "{app}" in " ".join(command)
        if in_command and apps is None:
            self.problems.append("runs.command uses {app}, so runs.apps must list the apps.")
        if apps is not None and not in_command:
            self.problems.append("runs.apps is set, but runs.command never uses {app}.")
        for option in READ_ONCE_OPTIONS:
            if option_count(command, option) > 1:
                self.problems.append(
                    f"runs.command gives {option} more than once. muninn takes the last one and "
                    "the gate reads the first, so give it once."
                )
        verb = command[:2]
        if tuple(verb) in SPENDING_COMMANDS:
            self._check_budget(command)
        if tuple(verb) in BENCH_COMMANDS:
            self._check_label(command, label)

    def _check_distinct_labels(
        self, command: tuple[str, ...], apps: tuple[str, ...] | None, rounds: int, label: str | None
    ) -> None:
        if label is None or tuple(command[:2]) not in BENCH_COMMANDS:
            return
        each_app: tuple[str | None, ...] = apps if apps is not None else (None,)
        labels = [fill(label, app, number) for number in range(1, rounds + 1) for app in each_app]
        if len(set(labels)) != len(labels):
            self.problems.append(
                f"runs.label {label!r} gives two slots the same label, so their runs cannot be "
                "told apart. Put {round} and {app} into runs.label."
            )

    def _check_budget(self, command: tuple[str, ...]) -> None:
        given = option_value(command, "--budget")
        if given is None:
            self.problems.append(
                f"runs.command `{' '.join(command[:2])}` must carry --budget, "
                "so that one run cannot spend without a limit."
            )
            return
        try:
            budget = float(given)
        except ValueError:
            budget = 0.0
        if budget <= 0:
            self.problems.append(f"--budget must be a number above 0, not {given!r}.")

    def _check_label(self, command: tuple[str, ...], label: str | None) -> None:
        verb = " ".join(command[:2])
        if label is None:
            self.problems.append(
                f"runs.command `{verb}` needs runs.label, "
                "so that the runs of this round can be told apart."
            )
            return
        option = label_option(command)
        given = option_value(command, option)
        if given is not None and given != label:
            self.problems.append(
                f"{option} {given!r} in runs.command differs from runs.label {label!r}."
            )

    def _ceiling(self, value: object) -> float | None:
        if isinstance(value, int | float) and not isinstance(value, bool) and value > 0:
            return float(value)
        self.problems.append("ceiling_usd must be a number above 0.")
        return None

    def _reader(self, value: object) -> tuple[str, tuple[str, ...]]:
        if not isinstance(value, dict) or not isinstance(value.get("script"), str):
            self.problems.append("reader.script must name the file that reads the runs.")
            return "", ()
        also = value.get("also", [])
        if not isinstance(also, list) or not all(isinstance(item, str) for item in also):
            self.problems.append("reader.also must be a list of file names.")
            also = []
        return value["script"], tuple(also)

    def _lines(self, value: object, field: str) -> tuple[Line, ...]:
        if not isinstance(value, list):
            self.problems.append(f"{field} must be a list of [metric, operator, number] lines.")
            return ()
        lines: list[Line] = []
        for position, item in enumerate(value, start=1):
            where = f"{field} line {position}"
            if not isinstance(item, list) or len(item) != 3:
                self.problems.append(f"{where} must be [metric, operator, number].")
                continue
            metric, operator, number = item
            if not isinstance(metric, str) or not metric:
                self.problems.append(f"{where} must start with the name of a metric.")
            elif operator not in (">", "<"):
                self.problems.append(
                    f"{where} has the operator {operator!r}; only '>' and '<' exist."
                )
            elif isinstance(number, bool) or not isinstance(number, int | float):
                self.problems.append(f"{where} must end with a number, not {number!r}.")
            else:
                lines.append(Line(metric, operator, float(number)))
        return tuple(lines)

    def _act(self, value: object) -> Act | None:
        if not isinstance(value, dict):
            self.problems.append("act.pass, act.fail and act.none must all be there.")
            return None
        texts: dict[str, str] = {}
        for key in ("pass", "fail", "none"):
            said = value.get(key)
            if isinstance(said, str) and said.strip():
                texts[key] = said
            else:
                self.problems.append(f"act.{key} must say who does what.")
        if len(texts) != 3:
            return None
        return Act(texts["pass"], texts["fail"], texts["none"])

    def _merge_branch(self, value: object) -> str | None:
        if value is None:
            return None
        if isinstance(value, dict) and isinstance(value.get("branch"), str) and value["branch"]:
            return str(value["branch"])
        self.problems.append("merge_gate.branch must name a branch.")
        return None


def option_value(arguments: tuple[str, ...] | list[str], option: str) -> str | None:
    """The value of `--option value` or `--option=value` in a list of arguments."""
    for position, argument in enumerate(arguments):
        if argument == option and position + 1 < len(arguments):
            return arguments[position + 1]
        if argument.startswith(option + "="):
            return argument[len(option) + 1 :]
    return None


def label_option(arguments: tuple[str, ...] | list[str]) -> str:
    """The option that names the new runs: --as for `bench rerun`, whose --label is the source."""
    return "--as" if tuple(arguments[:2]) == ("bench", "rerun") else "--label"


def option_count(arguments: tuple[str, ...] | list[str], option: str) -> int:
    return sum(
        1 for argument in arguments if argument == option or argument.startswith(option + "=")
    )


def fill(text: str, app: str | None, round_number: int) -> str:
    filled = text.replace("{round}", str(round_number))
    return filled if app is None else filled.replace("{app}", app)
