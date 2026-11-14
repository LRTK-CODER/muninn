from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver


@contextmanager
def open_checkpointer(home: Path) -> Iterator[SqliteSaver]:
    with SqliteSaver.from_conn_string(str(home / "muninn.db")) as saver:
        yield saver
