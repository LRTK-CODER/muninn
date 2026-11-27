import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from devgates.gh import GhError, gh

COMMENT_URL = re.compile(r"issuecomment-(\d+)")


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


def post_text(issue: int, body_file: Path) -> str:
    """Every text of the gates that goes to an issue goes through here, and only here. It gives
    what gh printed, which is the URL of the comment."""
    return gh("issue", "comment", str(issue), "--body-file", str(body_file))


def post_comment(issue: int, body_file: Path) -> Comment:
    printed = post_text(issue, body_file)
    found = COMMENT_URL.search(printed)
    if found is None:
        raise GhError(f"gh issue comment did not print the URL of the comment: {printed.strip()!r}")
    return fetch_comment(int(found.group(1)))
