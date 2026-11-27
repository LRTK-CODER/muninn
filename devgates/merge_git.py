import subprocess
from datetime import datetime
from pathlib import Path

from devgates.documents import is_document
from devgates.merge_model import ChangedFile

EMPTY_PATCH_ID = ""


class GitError(Exception):
    pass


def git(repo: Path, *arguments: str, stdin: str | None = None) -> str:
    result = subprocess.run(
        ["git", *arguments],
        cwd=repo,
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        said = result.stderr.strip() or f"exit code {result.returncode}"
        raise GitError(f"git {' '.join(arguments)}: {said}")
    return result.stdout


def has_ref(repo: Path, ref: str) -> bool:
    found = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        cwd=repo,
        capture_output=True,
        check=False,
    )
    return found.returncode == 0


def exists_at(repo: Path, commit: str, path: str) -> bool:
    found = subprocess.run(
        ["git", "cat-file", "-e", f"{commit}:{path}"], cwd=repo, capture_output=True, check=False
    )
    return found.returncode == 0


def toplevel(start: Path) -> Path:
    return Path(git(start, "rev-parse", "--show-toplevel").strip())


def head_commit(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD").strip()


def current_branch(repo: Path) -> str:
    return git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()


def is_clean(repo: Path) -> bool:
    return git(repo, "status", "--porcelain").strip() == ""


def resolve_base(repo: Path, base: str) -> str:
    """The remote's copy of the base when there is one, because a rebase goes onto that copy."""
    remote = f"origin/{base}"
    return remote if has_ref(repo, remote) else base


def fetch_base(repo: Path, base: str) -> None:
    """Bring the remote's copy of the base up to date. With no remote the local branch is used."""
    try:
        git(repo, "fetch", "--quiet", "origin", base)
    except GitError:
        return


def merge_base(repo: Path, base: str, head: str) -> str:
    return git(repo, "merge-base", resolve_base(repo, base), head).strip()


def merge_base_of_commits(repo: Path, base_commit: str, head: str) -> str:
    return git(repo, "merge-base", base_commit, head).strip()


def first_author_date(repo: Path, base_commit: str, head: str) -> datetime | None:
    """A rebase keeps author dates, so this stays the same when the branch is rebased."""
    printed = git(
        repo, "log", "--topo-order", "--reverse", "--format=%aI", f"{base_commit}..{head}"
    )
    first = printed.split()
    return datetime.fromisoformat(first[0]) if first else None


def changed_files(repo: Path, base_commit: str, head: str) -> tuple[ChangedFile, ...]:
    raw = git(repo, "diff", "--numstat", "-z", "--no-renames", base_commit, head)
    files = []
    for entry in raw.split("\0"):
        if not entry:
            continue
        added, deleted, path = entry.split("\t", 2)
        files.append(ChangedFile(path, _count(added), _count(deleted)))
    return tuple(files)


def _count(text: str) -> int:
    return 0 if text == "-" else int(text)


def patch_id_outside_documents(repo: Path, base_commit: str, head: str) -> str:
    paths = [
        f":(top,literal){file.path}"
        for file in changed_files(repo, base_commit, head)
        if not is_document(file.path)
    ]
    if not paths:
        return EMPTY_PATCH_ID
    diff = git(repo, "diff", "--no-renames", "--no-ext-diff", base_commit, head, "--", *paths)
    printed = git(repo, "patch-id", "--verbatim", stdin=diff).split()
    return printed[0] if printed else EMPTY_PATCH_ID


def same_code(repo: Path, base_oid: str, earlier: str, head: str) -> bool:
    """Whether the code outside documents of two commits is the same. A patch id leaves out where a
    hunk stands, so while both commits start from the same merge base the trees of the changed
    paths are compared. The patch id is the test only when a rebase moved the merge base."""
    earlier_base = merge_base_of_commits(repo, base_oid, earlier)
    head_base = merge_base_of_commits(repo, base_oid, head)
    if earlier_base != head_base:
        return patch_id_outside_documents(repo, earlier_base, earlier) == (
            patch_id_outside_documents(repo, head_base, head)
        )
    paths = sorted(
        {
            f":(top,literal){file.path}"
            for commit in (earlier, head)
            for file in changed_files(repo, earlier_base, commit)
            if not is_document(file.path)
        }
    )
    if not paths:
        return True
    return git(repo, "diff", "--name-only", "--no-renames", earlier, head, "--", *paths) == ""
