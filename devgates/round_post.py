import hashlib
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import yaml

from devgates.gh import GhError, gh
from devgates.post import Checked, check
from devgates.rule import BLOCK

COMMENT_URL = re.compile(r"issuecomment-(\d+)")
RUN_SETTINGS = ("command", "rounds", "parallel", "may_fail")


@dataclass(frozen=True, slots=True)
class Comment:
    id: int
    url: str
    created_at: str
    updated_at: str
    body: str


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def same_text(posted: str, read_back: str) -> bool:
    """GitHub may change line endings and trailing space, nothing else."""

    def plain(text: str) -> str:
        return text.replace("\r\n", "\n").strip()

    return plain(posted) == plain(read_back)


def fetch_comment(comment_id: int) -> Comment:
    answer = gh("api", f"repos/{{owner}}/{{repo}}/issues/comments/{comment_id}")
    try:
        data = json.loads(answer)
        return Comment(
            id=int(data["id"]),
            url=str(data["html_url"]),
            created_at=str(data["created_at"]),
            updated_at=str(data["updated_at"]),
            body=str(data["body"]),
        )
    except (ValueError, KeyError, TypeError) as error:
        raise GhError(f"gh api printed an unexpected comment: {error}") from error


def _spelled(node: yaml.Node | None) -> list[str]:
    """Every scalar under the node, as it is written in the file."""
    if isinstance(node, yaml.ScalarNode):
        return [str(node.value)]
    if isinstance(node, yaml.SequenceNode):
        return [text for item in node.value for text in _spelled(item)]
    return []


def rule_settings(text: str) -> str:
    """What a rule sets, as it is spelled in its ```round block: the arguments of runs.command,
    runs.rounds, runs.parallel, runs.may_fail, ceiling_usd and the number of each line of pass,
    fail and floors. Those numbers are set by the rule, not measured. A sentence of the block
    (act, no_floor) is not a setting and needs a source like the prose around it."""
    found = BLOCK.findall(text)
    root = yaml.compose(found[0], Loader=yaml.SafeLoader) if len(found) == 1 else None
    if not isinstance(root, yaml.MappingNode):
        return ""
    fields = {key.value: value for key, value in root.value if isinstance(key, yaml.ScalarNode)}
    settings: list[str] = []
    runs = fields.get("runs")
    if isinstance(runs, yaml.MappingNode):
        for key, value in runs.value:
            if isinstance(key, yaml.ScalarNode) and key.value in RUN_SETTINGS:
                settings += _spelled(value)
    settings += _spelled(fields.get("ceiling_usd"))
    for name in ("pass", "fail", "floors"):
        lines = fields.get(name)
        if isinstance(lines, yaml.SequenceNode):
            settings += [_spelled(line)[-1] for line in lines.value if _spelled(line)]
    return "\n".join(settings)


def _found_in(checked: Checked) -> str:
    return "".join(
        f"{found.document}:{found.line}  {found.number.text}  <-  "
        f"{found.origin.source}:{found.origin.line}\n"
        for found in checked.findings
        if found.origin is not None
    )


def post_text(
    issue: int,
    body_file: Path,
    sources: Sequence[Path],
    declared: Mapping[str, str] | None = None,
) -> str:
    """Every text of the gates that goes to an issue goes through here, and only here, and through
    the check of its numbers. It gives what gh printed, which is the URL of the comment."""
    arguments = ["issue", "comment", str(issue), "--body-file", str(body_file)]
    sys.stdout.write(_found_in(check(arguments, sources, declared)))
    return gh(*arguments)


def post_comment(
    issue: int,
    body_file: Path,
    sources: Sequence[Path],
    declared: Mapping[str, str] | None = None,
) -> Comment:
    printed = post_text(issue, body_file, sources, declared)
    found = COMMENT_URL.search(printed)
    if found is None:
        raise GhError(f"gh issue comment did not print the URL of the comment: {printed.strip()!r}")
    return fetch_comment(int(found.group(1)))
