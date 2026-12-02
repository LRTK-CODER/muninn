import json
import re
import threading
from collections.abc import Mapping
from pathlib import Path
from uuid import uuid4

from muninn.core.audit import is_agent_id
from muninn.core.ledger import Candidate

REPLIES_FOLDER = "replies"
CANDIDATES_FILE = "candidates.json"
_SUFFIXES = (".json", ".md")


class Replies:
    """What muninn keeps of the sub-agents of an audit whose ledger it keeps, in the bookkeeping
    folder of the node: the last reply of each sub-agent that has an agent ID, and the candidates
    the hunters proposed. The main agent reads the replies, never the candidates file.

    A reply that is one JSON value is kept pretty-printed as `<agent_id>.json`, so that a range of
    its lines is a usable attachment. Any other reply is kept as it came, as `<agent_id>.md`.
    """

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self._lock = threading.Lock()

    @property
    def folder(self) -> Path:
        return self._directory / REPLIES_FOLDER

    def start(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)

    def keep(self, agent_id: str, text: str) -> str:
        """Keep the reply of the agent and return the path the main agent reads it at."""
        if not is_agent_id(agent_id):
            raise ValueError(
                f"{agent_id!r} is not a canonical agent ID, so no reply is kept for it"
            )
        try:
            parsed = loads_strict(text)
        except (ValueError, RecursionError):
            suffix, body = ".md", text
        else:
            suffix, body = ".json", json.dumps(parsed, indent=2, ensure_ascii=False)
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            for other in _SUFFIXES:
                (self.folder / f"{agent_id}{other}").unlink(missing_ok=True)
            _write(self.folder / f"{agent_id}{suffix}", body)
        return f"/{REPLIES_FOLDER}/{agent_id}{suffix}"

    def read(self, agent_id: str) -> str | None:
        if not is_agent_id(agent_id):
            return None
        for suffix in _SUFFIXES:
            path = self.folder / f"{agent_id}{suffix}"
            if path.is_file() and not path.is_symlink():
                return path.read_text(encoding="utf-8")
        return None

    def path_of(self, agent_id: str) -> str | None:
        """The path the main agent reads the reply of the agent at, or None when none is kept."""
        if not is_agent_id(agent_id):
            return None
        for suffix in _SUFFIXES:
            if (self.folder / f"{agent_id}{suffix}").is_file():
                return f"/{REPLIES_FOLDER}/{agent_id}{suffix}"
        return None

    def agents(self) -> list[str]:
        if not self.folder.is_dir():
            return []
        return sorted(path.stem for path in self.folder.iterdir() if path.suffix in _SUFFIXES)

    def candidates(self) -> dict[str, Candidate]:
        with self._lock:
            return self._candidates()

    def remember(self, found: Mapping[str, Candidate]) -> None:
        """Remember the candidates by fingerprint. A candidate of a fingerprint that is remembered
        already replaces it."""
        if not found:
            return
        with self._lock:
            kept = {**self._candidates(), **found}
            data = {
                fingerprint: {
                    "title": candidate.title,
                    "proposed_verdict": candidate.proposed_verdict,
                    "agent_id": candidate.agent_id,
                }
                for fingerprint, candidate in kept.items()
            }
            self._directory.mkdir(parents=True, exist_ok=True)
            _write(self._directory / CANDIDATES_FILE, json.dumps(data, indent=2))

    def _candidates(self) -> dict[str, Candidate]:
        path = self._directory / CANDIDATES_FILE
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return {
            fingerprint: Candidate(entry["title"], entry["proposed_verdict"], entry["agent_id"])
            for fingerprint, entry in data.items()
        }


def _constant(constant: str) -> object:
    raise ValueError(f"{constant} is not a JSON value")


def loads_strict(text: str) -> object:
    """The JSON value of the text. Raises ValueError for text that is not one, NaN and Infinity
    included: the rule muninn's send-back check holds a sub-agent's reply to."""
    return json.loads(text, parse_constant=_constant)


_FENCE = re.compile(
    r"\s*```[ \t]*(?:json)?[ \t]*\r?\n(?P<inside>.*?)\r?\n[ \t]*```\s*", re.I | re.S
)


def unfenced(reply: str) -> str:
    """The text inside the fence when the reply is exactly one code fence, untagged or tagged
    json in any case, with only whitespace around it, and that text is one JSON value. Any other
    reply is returned as it is. The text inside is cut from the reply, not rebuilt from lines."""
    match = _FENCE.fullmatch(reply)
    if match is None:
        return reply
    inside = match["inside"]
    try:
        loads_strict(inside)
    except (ValueError, RecursionError):
        return reply
    return inside


def _write(target: Path, text: str) -> None:
    temporary = target.with_name(f".muninn-write-{uuid4().hex}.tmp")
    try:
        temporary.write_bytes(text.encode("utf-8", errors="replace"))
        temporary.replace(target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
