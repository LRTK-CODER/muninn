import os
import re
import signal
import subprocess
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Protocol

from devgates.muninn import (
    CodexUsage,
    MuninnError,
    SpendStatus,
    codex_usage_now,
    muninn_command,
    spend_status,
)
from devgates.round_flow import SUBSCRIPTION_PROVIDER, FlowError, api_providers, providers_of
from devgates.round_git import measured_commit
from devgates.round_integrity import check_integrity
from devgates.round_model import Manifest, Slot, SlotState
from devgates.round_store import (
    RefusedError,
    RoundPaths,
    load_manifest,
    save_manifest,
    write_atomically,
)
from devgates.rule import option_value
from muninn.adapters.paths import muninn_home
from muninn.adapters.run_store import LocalRunStore
from muninn.core.errors import RunNotFoundError

FIVE_HOUR_USAGE_LIMIT = 60
WEEK_USAGE_LIMIT = 70
RUN_LINE = re.compile(r"^(?:New run|Run) (\d{8}-\d{6}-[0-9a-f]{4})\b", re.MULTILINE)


class RunLookup(Protocol):
    """The stored runs of muninn, as far as a round needs them."""

    def started_at(self, run_id: str) -> datetime | None: ...

    def with_note(self, note: str) -> list[tuple[str, datetime]]: ...


class StoreLookup:
    def __init__(self) -> None:
        self._store = LocalRunStore(muninn_home())

    def started_at(self, run_id: str) -> datetime | None:
        try:
            return as_utc(self._store.get_run(run_id).started_at)
        except RunNotFoundError:
            return None

    def with_note(self, note: str) -> list[tuple[str, datetime]]:
        return [
            (run.id, as_utc(run.started_at)) for run in self._store.list_runs() if run.note == note
        ]


def as_utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def parse_time(text: str) -> datetime:
    return as_utc(datetime.fromisoformat(text))


def now_text() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def budget_of(arguments: tuple[str, ...]) -> float | None:
    given = option_value(arguments, "--budget")
    return float(given) if given is not None else None


def over_ceiling(
    ceiling: float, spent: float, running_budgets: float, budget: float | None
) -> str | None:
    """Pure: why a slot must not start, or None. A slot without a budget is held back only when
    the money already spent and promised has reached the ceiling."""
    promised = spent + running_budgets
    if budget is None:
        if promised >= ceiling:
            return (
                f"the ceiling of ${ceiling:.2f} is reached: ${spent:.2f} spent and "
                f"${running_budgets:.2f} promised to the slots now running"
            )
        return None
    if promised + budget > ceiling:
        return (
            f"starting this slot could pass the ceiling of ${ceiling:.2f}: ${spent:.2f} spent, "
            f"${running_budgets:.2f} promised to the slots now running, ${budget:.2f} for this one"
        )
    return None


def codex_usage_reason(usage: CodexUsage) -> str | None:
    """Pure: why the Codex login is too busy for another slot, or None."""
    if usage.five_hour is None and usage.week is None:
        return (
            "the status of the Codex login shows neither the 5-hour nor the 7-day usage, "
            "so its usage is not known"
        )
    if usage.five_hour is not None and usage.five_hour > FIVE_HOUR_USAGE_LIMIT:
        return f"the Codex 5-hour usage is {usage.five_hour}%, over {FIVE_HOUR_USAGE_LIMIT}%"
    if usage.week is not None and usage.week > WEEK_USAGE_LIMIT:
        return f"the Codex 7-day usage is {usage.week}%, over {WEEK_USAGE_LIMIT}%"
    return None


def run_ids_in(*texts: str) -> tuple[str, ...]:
    found: dict[str, None] = {}
    for text in texts:
        found.update(dict.fromkeys(RUN_LINE.findall(text)))
    return tuple(found)


def process_is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@dataclass(slots=True)
class _Live:
    slot: Slot
    process: subprocess.Popen[bytes]
    handles: tuple[IO[bytes], IO[bytes]]
    budget: float | None


@dataclass(frozen=True, slots=True)
class StartResult:
    stopped: str | None
    done: int
    pending: int
    lost: int


def start_round(
    name: str,
    checkout: Path,
    lookup: RunLookup | None = None,
    poll_seconds: float = 0.05,
) -> StartResult:
    paths = RoundPaths(name)
    manifest = load_manifest(paths)
    if paths.verdict.is_file():
        raise RefusedError(
            f"Round {name} has a verdict already, so no run is started under it. "
            f"Read it with: python -m devgates.round read {name}."
        )
    problems = check_integrity(manifest)
    if problems:
        raise RefusedError(
            f"Round {name} cannot start, because its rule is no longer the frozen one:\n"
            + "\n".join(f"- {problem}" for problem in problems)
        )
    commit = _commit_or_refuse(manifest, checkout)
    status = _status_or_refuse(checkout)
    providers = _check_caps(manifest, checkout, status)
    _acquire_lock(paths)
    try:
        if manifest.commit is None:
            manifest = replace(manifest, commit=commit)
            save_manifest(paths, manifest)
        manifest = _recover_running(paths, manifest)
        setup = _Setup(paths, checkout, lookup or StoreLookup(), providers, poll_seconds)
        return _Round(setup, manifest).run()
    finally:
        paths.lock.unlink(missing_ok=True)


def _commit_or_refuse(manifest: Manifest, checkout: Path) -> str:
    commit = measured_commit(checkout)
    if manifest.commit is not None and manifest.commit != commit:
        raise RefusedError(
            f"Round {manifest.name} was started from the commit {manifest.commit}, and this "
            f"checkout is at {commit}. A round measures one commit. Check out {manifest.commit}, "
            "or freeze a new round for the new commit."
        )
    return commit


def _status_or_refuse(checkout: Path) -> SpendStatus:
    try:
        return spend_status(checkout)
    except MuninnError as error:
        raise RefusedError(
            "The muninn in this checkout cannot report its spending cap, so no run is started. "
            f"Use a checkout of a muninn with `spend status --json`. {error}"
        ) from error


def _check_caps(
    manifest: Manifest, checkout: Path, status: SpendStatus
) -> dict[str, frozenset[str]]:
    providers: dict[str, frozenset[str]] = {}
    for slot in manifest.slots:
        if slot.state is not SlotState.PENDING:
            continue
        try:
            providers[slot.id] = providers_of(slot.arguments, checkout)
        except FlowError as error:
            raise RefusedError(f"Slot {slot.id} cannot start: {error}") from error
        for provider in sorted(api_providers(providers[slot.id])):
            if status.caps.get(provider) is None:
                raise RefusedError(
                    f"Slot {slot.id} runs a flow billed to the {provider} API, and {provider} has "
                    f"no spending cap. The user sets one: muninn spend cap {provider} <dollars>."
                )
    return providers


def _acquire_lock(paths: RoundPaths) -> None:
    if paths.lock.is_file():
        holder = paths.lock.read_text(encoding="utf-8").strip()
        if holder.isdigit() and int(holder) != os.getpid() and process_is_alive(int(holder)):
            raise RefusedError(f"Round {paths.name} is being started by process {holder} already.")
    write_atomically(paths.lock, str(os.getpid()))


def _recover_running(paths: RoundPaths, manifest: Manifest) -> Manifest:
    for slot in manifest.slots:
        if slot.state is not SlotState.RUNNING:
            continue
        if slot.pid is not None and process_is_alive(slot.pid):
            raise RefusedError(
                f"Slot {slot.id} is still running as process {slot.pid}. Wait for it to end."
            )
        manifest = manifest.with_slot(slot.with_changes(state=SlotState.LOST, ended_at=now_text()))
    save_manifest(paths, manifest)
    return manifest


@dataclass(frozen=True, slots=True)
class _Setup:
    paths: RoundPaths
    checkout: Path
    lookup: RunLookup
    providers: dict[str, frozenset[str]]
    poll_seconds: float


class _Round:
    def __init__(self, setup: _Setup, manifest: Manifest) -> None:
        self.paths = setup.paths
        self.checkout = setup.checkout
        self.lookup = setup.lookup
        self.providers = setup.providers
        self.poll_seconds = setup.poll_seconds
        self.manifest = manifest
        self.live: dict[str, _Live] = {}
        self.stopped: str | None = None

    def run(self) -> StartResult:
        pending = [slot for slot in self.manifest.slots if slot.state is SlotState.PENDING]
        while True:
            self._reap()
            while self.stopped is None and pending and len(self.live) < self.manifest.rule.parallel:
                reason = self._reason_not_to_start(pending[0])
                if reason is not None:
                    self.stopped = f"Slot {pending[0].id} was not started: {reason}."
                    break
                self._launch(pending.pop(0))
            if not self.live:
                break
            try:
                time.sleep(self.poll_seconds)
            except KeyboardInterrupt:
                self._interrupt()
        return self._finish()

    def _interrupt(self) -> None:
        self.stopped = "The start command was interrupted."
        for live in self.live.values():
            live.process.send_signal(signal.SIGINT)

    def _reason_not_to_start(self, slot: Slot) -> str | None:
        rule = self.manifest.rule
        try:
            spent = self._spent()
            reason = over_ceiling(
                rule.ceiling_usd,
                spent,
                sum(live.budget or 0.0 for live in self.live.values()),
                budget_of(slot.arguments),
            )
            if reason is None and SUBSCRIPTION_PROVIDER in self.providers.get(slot.id, ()):
                reason = codex_usage_reason(codex_usage_now(self.checkout))
        except MuninnError as error:
            return f"muninn could not be asked: {error}"
        return reason

    def _spent(self) -> float:
        run_ids = self.manifest.run_ids()
        if not run_ids:
            return 0.0
        return sum(spend_status(self.checkout, run_ids).runs.values())

    def _launch(self, slot: Slot) -> None:
        self.paths.slots.mkdir(parents=True, exist_ok=True)
        out_path, err_path = (
            self.paths.slots / f"{slot.id}{suffix}" for suffix in (".out", ".err")
        )
        out, err = out_path.open("wb"), err_path.open("wb")
        process = subprocess.Popen(
            [*muninn_command(), *slot.arguments],
            cwd=self.checkout,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
        )
        running = slot.with_changes(
            state=SlotState.RUNNING,
            started_at=now_text(),
            pid=process.pid,
            stdout=str(out_path.relative_to(self.paths.directory)),
            stderr=str(err_path.relative_to(self.paths.directory)),
        )
        self._record(running)
        self.live[slot.id] = _Live(running, process, (out, err), budget_of(slot.arguments))

    def _reap(self) -> None:
        for slot_id, live in list(self.live.items()):
            code = live.process.poll()
            if code is None:
                continue
            for handle in live.handles:
                handle.close()
            del self.live[slot_id]
            self._record(self._finished(live.slot, code))

    def _finished(self, slot: Slot, exit_code: int) -> Slot:
        out = (self.paths.slots / f"{slot.id}.out").read_text(encoding="utf-8", errors="replace")
        err = (self.paths.slots / f"{slot.id}.err").read_text(encoding="utf-8", errors="replace")
        ended = now_text()
        ids = list(run_ids_in(out, err))
        if slot.label is not None and slot.started_at is not None:
            began = parse_time(slot.started_at)
            ids += [
                run_id
                for run_id, started in self.lookup.with_note(slot.label)
                if began <= started <= parse_time(ended)
            ]
        return slot.with_changes(
            state=SlotState.DONE,
            ended_at=ended,
            exit_code=exit_code,
            run_ids=tuple(dict.fromkeys(ids)),
        )

    def _record(self, slot: Slot) -> None:
        self.manifest = self.manifest.with_slot(slot)
        save_manifest(self.paths, self.manifest)

    def _finish(self) -> StartResult:
        count = dict.fromkeys(SlotState, 0)
        for slot in self.manifest.slots:
            count[slot.state] += 1
        result = StartResult(
            self.stopped, count[SlotState.DONE], count[SlotState.PENDING], count[SlotState.LOST]
        )
        write_atomically(
            self.paths.ended,
            f"ended_at: {now_text()}\n"
            f"stopped: {self.stopped or 'no, every slot that could run has run'}\n"
            f"done: {result.done}\npending: {result.pending}\nlost: {result.lost}\n",
        )
        return result
