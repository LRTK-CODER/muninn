import hashlib
import shutil
from pathlib import Path


def snapshot_source(source: Path, destination: Path) -> str:
    shutil.copytree(source, destination, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    return f"content-sha256:{_content_sha256(destination)}"


def _content_sha256(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix().encode()
        if path.is_symlink():
            digest.update(b"L\0" + relative + b"\0" + str(path.readlink()).encode() + b"\0")
        elif path.is_file():
            digest.update(b"F\0" + relative + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()
