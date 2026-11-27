from typing import Literal

import yaml

from devgates.round_model import Manifest, Verdict, make_slots
from devgates.round_store import RoundPaths, save_manifest, save_verdict
from devgates.rule import Problems, RoundRule, parse_rule

Result = Literal["pass", "fail", "none"]


def rule_for(name: str, branch: str | None) -> RoundRule:
    data: dict[str, object] = {
        "round": name,
        "issue": 314,
        "runs": {"command": ["run", "start", "demo", "--budget", "1"], "rounds": 1},
        "ceiling_usd": 10,
        "reader": {"script": "read.py", "also": []},
        "pass": [["paired_f3_delta", ">", 0.05]],
        "fail": [["paired_f3_delta", "<", -0.05]],
        "floors": [["f3_delta", ">", -0.1]],
        "act": {"pass": "Claude merges.", "fail": "Claude reports.", "none": "Claude reports."},
    }
    if branch is not None:
        data["merge_gate"] = {"branch": branch}
    block = yaml.safe_dump(data, sort_keys=False)
    parsed = parse_rule(f"The rule.\n\n```round\n{block}```\n")
    assert not isinstance(parsed, Problems), parsed
    return parsed


def store_round(
    name: str,
    *,
    branch: str | None,
    commit: str | None,
    verdict: Result | None,
    frozen_at: str = "2026-11-27T06:00:00Z",
    comment_id: int = 777,
) -> None:
    """A round as `freeze`, `start` and `read` leave it in the records folder."""
    rule = rule_for(name, branch)
    paths = RoundPaths(name)
    manifest = Manifest(
        name=name,
        issue=314,
        comment_id=comment_id,
        comment_url=f"https://github.com/o/r/issues/314#issuecomment-{comment_id}",
        frozen_at=frozen_at,
        body_sha256="0" * 64,
        files={},
        rule=rule,
        slots=make_slots(rule),
        commit=commit,
    )
    save_manifest(paths, manifest)
    if verdict is not None:
        save_verdict(
            paths,
            Verdict(
                result=verdict,
                reasons=(f"stored as {verdict} by hand",),
                metrics={},
                per_app={},
                decided_at="2026-11-27T08:00:00Z",
            ),
        )
