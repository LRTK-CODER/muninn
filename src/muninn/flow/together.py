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


class Line[Job]:
    """The jobs of one call in their order, taken one at a time by the workers that run them.

    `may_start` is asked under the lock of the line, once for each job taken, so it is asked in the
    order of the jobs. The first time it says no the line is closed for good: `on_closed` is
    called once with every job that was not taken, and no job is taken after that. `never_taken`
    holds the same jobs."""

    def __init__(
        self,
        jobs: Sequence[Job],
        may_start: Callable[[], bool],
        on_closed: Callable[[list[tuple[int, Job]]], None] | None = None,
    ) -> None:
        self._jobs = list(jobs)
        self._may_start = may_start
        self._on_closed = on_closed
        self._lock = threading.Lock()
        self._next = 0
        self._closed = False

    def take(self) -> tuple[int, Job] | None:
        """The next job and its place in the line, or None when the line is closed or empty."""
        with self._lock:
            if self._closed or self._next == len(self._jobs):
                return None
            if not self._may_start():
                self._closed = True
                if self._on_closed is not None:
                    self._on_closed(list(enumerate(self._jobs))[self._next :])
                return None
            index = self._next
            self._next += 1
            return index, self._jobs[index]

    def never_taken(self) -> list[tuple[int, Job]]:
        """The jobs that were not taken, with their places, in order."""
        with self._lock:
            return list(enumerate(self._jobs))[self._next :]
