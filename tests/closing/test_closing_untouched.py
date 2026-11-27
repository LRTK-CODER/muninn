import re

from audit_fixtures import needs_node
from closing.closing_support import PROJECT, Pool, digest, git_status, said
from muninn.core.skills import skill_path

pytestmark = needs_node

OWNED = [
    r"muninn\.db(-journal|-wal|-shm)?",
    r"spend\.db(-journal|-wal|-shm)?",
    r"prices/litellm\.json",
    r"projects/[^/]+/(source/.*|runs/[^/]+/(flow\.json|run\.lock|nodes/[^/]+/"
    r"(result\.json|conversation\.jsonl|handles\.json|bookkeeping/.*|output/.*|"
    r"subagents/\d+/(agent\.json|conversation\.jsonl))))",
]


def test_08_nothing_else_changed(
    pool: Pool,
    complete_audit: object,
    corrected_audit: object,
    late_agent_audit: object,
    capped_audit: object,
    incomplete_audit: object,
    open_work_audit: object,
    stale_report_audit: object,
    without_node: object,
    bookkeeping_audit: object,
    hunting_audit: object,
) -> None:
    changed = [s.root.name for s in pool.scratches if digest(s.source) != s.source_before]
    assert changed == [], said("8 the target folders are unchanged", changed)
    copies = [
        s.root.name
        for s in pool.scratches
        if digest(s.home / "projects" / PROJECT / "source") != s.source_before
    ]
    assert copies == [], said("8 the stored copies of the target are unchanged", copies)
    assert digest(skill_path("security-audit")) == pool.before.skill_digest, said(
        "8 the bundled skill is unchanged"
    )
    assert git_status() == pool.before.git_status, said("8 the checkout's git status is unchanged")
    stray = sorted(
        f"{s.root.name}/{p.relative_to(s.home).as_posix()}"
        for s in pool.scratches
        for p in s.home.rglob("*")
        if p.is_file() and not any(re.fullmatch(o, p.relative_to(s.home).as_posix()) for o in OWNED)
    )
    assert stray == [], said("8 the scratch homes hold only owned paths", stray)
