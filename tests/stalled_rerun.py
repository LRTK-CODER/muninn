import sys
import time
from pathlib import Path

from demo import SCHEMAS, demo_model
from fakes import provider_for
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.core.flow import load_flow
from muninn.core.models import JsonObject
from muninn.flow.runner import Engine
from sample_prices import sample_prices

STALL_SECONDS = 600


class StalledReader(LocalRunStore):
    def __init__(self, home: Path, ready: Path) -> None:
        super().__init__(home)
        self._ready = ready

    def read_messages(self, run_id: str, node_id: str) -> list[JsonObject]:
        self._ready.touch()
        time.sleep(STALL_SECONDS)
        return super().read_messages(run_id, node_id)


def main(home: Path, flow_path: Path, source_run_id: str, from_node: str, ready: Path) -> None:
    store = StalledReader(home, ready)
    with open_checkpointer(home) as saver:
        engine = Engine(store, provider_for(demo_model()), saver, SCHEMAS, prices=sample_prices())
        engine.rerun(source_run_id, load_flow(flow_path, SCHEMAS), from_node)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4], Path(sys.argv[5]))
