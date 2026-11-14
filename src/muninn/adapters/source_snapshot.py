import hashlib
import os
import shutil
import struct
from pathlib import Path, PurePosixPath

GIT_DIR_NAME = ".git"
OS_METADATA_FILE_NAMES = frozenset({".DS_Store", "Thumbs.db", "desktop.ini"})
APPLE_DOUBLE_PREFIX = "._"
APPLE_DOUBLE_MAGIC = b"\x00\x05\x16\x07"
_LENGTH = struct.Struct(">Q")


def snapshot_source(source: Path, destination: Path) -> str:
    shutil.copytree(source, destination, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    return f"content-sha256:{tree_sha256(destination)}"


def tree_sha256(root: Path) -> str:
    """Hash a source tree with the algorithm OML records in its answer files.

    Directories are visited from a stack, so every file of a directory is hashed before the
    last subdirectory found there is entered. Changing the order changes the hash.
    """
    digest = hashlib.sha256()
    pending = [PurePosixPath()]
    while pending:
        relative_dir = pending.pop()
        for entry in _sorted_entries(root / relative_dir):
            relative = relative_dir / entry.name
            if relative == PurePosixPath(GIT_DIR_NAME):
                continue
            if entry.is_symlink():
                target = os.fsencode(Path(entry.path).readlink())
                digest.update(_record(b"L", relative, hashlib.sha256(target).digest()))
            elif entry.is_dir(follow_symlinks=False):
                pending.append(relative)
            elif entry.is_file(follow_symlinks=False):
                if _is_os_metadata_file(Path(entry.path)):
                    continue
                digest.update(_record(b"F", relative, _file_sha256(Path(entry.path))))
            else:
                raise OSError(f"cannot hash {relative}: not a file, directory, or link")
    return digest.hexdigest()


def _sorted_entries(directory: Path) -> list[os.DirEntry[str]]:
    with os.scandir(directory) as entries:
        return sorted(entries, key=lambda entry: os.fsencode(entry.name))


def _record(kind: bytes, relative: PurePosixPath, content_digest: bytes) -> bytes:
    path = os.fsencode(str(relative))
    return kind + _LENGTH.pack(len(path)) + path + content_digest


def _file_sha256(path: Path) -> bytes:
    with path.open("rb") as reader:
        return hashlib.file_digest(reader, "sha256").digest()


def _is_os_metadata_file(path: Path) -> bool:
    if path.name in OS_METADATA_FILE_NAMES:
        return True
    if not path.name.startswith(APPLE_DOUBLE_PREFIX) or path.name == APPLE_DOUBLE_PREFIX:
        return False
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as reader:
        return reader.read(len(APPLE_DOUBLE_MAGIC)) == APPLE_DOUBLE_MAGIC
