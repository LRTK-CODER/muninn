import os
from pathlib import Path


def muninn_home() -> Path:
    configured = os.environ.get("MUNINN_HOME")
    return Path(configured) if configured else Path.home() / ".muninn"
