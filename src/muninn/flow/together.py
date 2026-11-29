import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor


class Together:
    """How the tools that start several sub-agents with one call run them: no more than `limit` at
    once, the limit of the sub-agents of the node."""

    def __init__(self, limit: int) -> None:
        self._limit = limit

    def run[Job, Result](self, jobs: Sequence[Job], work: Callable[[Job], Result]) -> list[Result]:
        """Run `work` for the jobs together, and return the results in the order of the jobs. An
        error that is not a failed model call, such as the budget or a usage limit, lets the
        others finish and is raised afterwards, the first one that happened."""
        errors: list[BaseException] = []
        lock = threading.Lock()

        def guarded(job: Job) -> tuple[Result] | None:
            try:
                return (work(job),)
            except BaseException as error:  # noqa: BLE001
                with lock:
                    errors.append(error)
                return None

        with ThreadPoolExecutor(max_workers=max(1, min(self._limit, len(jobs)))) as pool:
            finished = list(pool.map(guarded, jobs))
        if errors:
            raise errors[0]
        return [item[0] for item in finished if item is not None]
