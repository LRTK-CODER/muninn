import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from itertools import count


class Together:
    """How the tools that start several sub-agents with one call hand out agent IDs and run them:
    no more than `limit` at once, the limit of the sub-agents of the node."""

    def __init__(self, used: Callable[[], frozenset[str]], limit: int) -> None:
        self._used = used
        self._limit = limit
        self._handed_out: set[str] = set()
        self._lock = threading.Lock()

    def ids(self, prefix: str, number: int) -> list[str]:
        """The agent IDs of the next sub-agents: `<prefix>-1` and on, leaving out an ID the run
        used already or another call holds. The IDs are held from here on, since a sub-agent takes
        its ID only when it starts."""
        with self._lock:
            used = self._used() | self._handed_out
            free = (name for n in count(1) if (name := f"{prefix}-{n}") not in used)
            ids = [next(free) for _ in range(number)]
            self._handed_out.update(ids)
        return ids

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
