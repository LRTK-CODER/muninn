import sys
import time
from collections.abc import Sequence
from pathlib import Path

from langchain_core.messages import AIMessage, BaseMessage

from demo import SCHEMAS, demo_model
from fakes import provider_for
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.core.flow import load_flow
from muninn.flow.runner import Engine
from sample_prices import sample_prices

HANG_SECONDS = 600


def main(home: Path, flow_path: Path, resume_run_id: str | None) -> None:
    model = demo_model()
    respond = model.respond

    def hang(messages: Sequence[BaseMessage]) -> AIMessage:
        time.sleep(HANG_SECONDS)
        return respond(messages)

    model.respond = hang
    store = LocalRunStore(home)
    [project] = store.list_projects()
    with open_checkpointer(home) as saver:
        engine = Engine(store, provider_for(model), saver, SCHEMAS, prices=sample_prices())
        if resume_run_id is None:
            engine.start(project, load_flow(flow_path, SCHEMAS))
        else:
            engine.resume(resume_run_id)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3] if len(sys.argv) > 3 else None)
