import subprocess
from datetime import datetime

from devgates.muninn import uv_program
from devgates.paths import main_checkout
from devgates.round_integrity import check_integrity, resolve
from devgates.round_model import Manifest, SlotState, Verdict
from devgates.round_start import RunLookup, StoreLookup, parse_time
from devgates.round_store import (
    RoundPaths,
    load_manifest,
    load_verdict,
    round_lock,
    save_verdict,
    write_atomically,
)
from devgates.round_verdict import Evidence, ReaderOutput, decide, parse_reader_output

STDERR_TAIL = 600


def baseline_run_ids(manifest: Manifest) -> frozenset[str]:
    name = manifest.rule.baseline_runs
    if name is None:
        return frozenset()
    path = resolve(name)
    if not path.is_file():
        return frozenset()
    ids: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        words = line.split("#", 1)[0].split()
        if words:
            ids.add(words[0])
    return frozenset(ids)


def run_reader(manifest: Manifest, paths: RoundPaths) -> tuple[ReaderOutput | str, str]:
    """Run the reader. Its output as text is the second part, whatever happened."""
    script = resolve(manifest.rule.reader_script)
    result = subprocess.run(
        [uv_program(), "run", "python", str(script), str(paths.manifest)],
        cwd=main_checkout(),
        capture_output=True,
        text=True,
        check=False,
    )
    printed = result.stdout
    if result.stderr:
        printed += "\n--- stderr ---\n" + result.stderr
    if result.returncode != 0:
        tail = result.stderr.strip()[-STDERR_TAIL:]
        return f"The reader failed with exit code {result.returncode}: {tail}", printed
    return parse_reader_output(result.stdout), printed


def read_round(name: str, lookup: RunLookup | None = None) -> tuple[Verdict, bool]:
    """The verdict of a round and whether it is stored. A verdict that is stored is read back and
    never decided again. A round with unfinished slots is not stored, since it can still go on."""
    paths = RoundPaths(name)
    load_manifest(paths)
    stored = load_verdict(paths)
    if stored is not None:
        return stored, True
    with round_lock(paths, "read"):
        stored = load_verdict(paths)
        if stored is not None:
            return stored, True
        return _decide(paths, lookup)


def _decide(paths: RoundPaths, lookup: RunLookup | None) -> tuple[Verdict, bool]:
    manifest = load_manifest(paths)
    integrity = tuple(check_integrity(manifest))
    unfinished = tuple(
        slot.id for slot in manifest.slots if slot.state in (SlotState.PENDING, SlotState.RUNNING)
    )
    lost = tuple(slot.id for slot in manifest.slots if slot.state is SlotState.LOST)
    failed = {
        slot.id: slot.exit_code
        for slot in manifest.slots
        if slot.state is SlotState.DONE and slot.exit_code not in (None, 0)
    }
    runless = tuple(
        slot.id
        for slot in manifest.slots
        if slot.state is SlotState.DONE and slot.exit_code == 0 and not slot.run_ids
    )
    too_few = len(lost) + len(failed) + len(runless) > manifest.rule.may_fail
    reader: ReaderOutput | str | None = None
    printed = "The reader did not run: " + _why_not(integrity, unfinished, too_few=too_few) + "\n"
    if not (integrity or unfinished or too_few):
        reader, printed = run_reader(manifest, paths)
    round_runs = frozenset(manifest.run_ids())
    store = lookup or StoreLookup()
    starts: dict[str, datetime | None] = {run: store.started_at(run) for run in round_runs}
    evidence = Evidence(
        integrity=integrity,
        unfinished=unfinished,
        lost=lost,
        failed=failed,
        runless=runless,
        required_runs=tuple(
            dict.fromkeys(
                run
                for slot in manifest.slots
                if slot.state is SlotState.DONE and slot.exit_code == 0
                for run in slot.run_ids
            )
        ),
        reader=reader,
        round_runs=round_runs,
        baseline_runs=baseline_run_ids(manifest),
        run_starts=starts,
        frozen_at=parse_time(manifest.frozen_at),
    )
    verdict = decide(manifest.rule, evidence)
    if unfinished:
        return verdict, False
    write_atomically(paths.read_text, printed)
    save_verdict(paths, verdict)
    return verdict, True


def _why_not(integrity: tuple[str, ...], unfinished: tuple[str, ...], *, too_few: bool) -> str:
    if integrity:
        return "the frozen rule changed."
    if unfinished:
        return "a slot is not finished."
    return "more slots are missing than the rule allows." if too_few else "unknown."
