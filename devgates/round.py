import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from devgates.gh import GhError
from devgates.muninn import MuninnError
from devgates.post import PostRefusedError
from devgates.round_flow import FlowError
from devgates.round_integrity import files_of_rule, hash_file, resolve
from devgates.round_model import Manifest, Verdict, make_slots
from devgates.round_post import post_comment, post_text, rule_settings, same_text, sha256_text
from devgates.round_read import read_round
from devgates.round_start import RunLookup, start_round
from devgates.round_store import (
    RefusedError,
    RoundPaths,
    describe_verdict,
    load_manifest,
    load_verdict,
    save_manifest,
    write_atomically,
)
from devgates.rule import Problems, parse_rule

REFUSED = 2
STOPPED_EARLY = 3


def say(text: str) -> None:
    sys.stdout.write(text + "\n")


def freeze(rule_file: Path, sources: Sequence[Path] = ()) -> Manifest:
    text = rule_file.read_text(encoding="utf-8")
    rule = parse_rule(text)
    if isinstance(rule, Problems):
        raise RefusedError(
            f"{rule_file} is not a rule that can be frozen:\n"
            + "\n".join(f"- {sentence}" for sentence in rule.sentences)
        )
    paths = RoundPaths(rule.name)
    if paths.directory.exists():
        raise RefusedError(
            f"A round named {rule.name} is frozen already, and a frozen rule is never replaced. "
            "Give the new rule another round name."
        )
    files: dict[str, str] = {}
    for name in files_of_rule(rule.reader_script, rule.reader_also, rule.baseline_runs):
        digest = hash_file(name)
        if digest is None:
            raise RefusedError(f"The file {name} that the rule names does not exist.")
        files[name] = digest
    comment = post_comment(
        rule.issue,
        rule_file,
        [*(resolve(name) for name in files), *sources],
        {"the settings of the ```round block": rule_settings(text)},
    )
    if not same_text(text, comment.body):
        raise RefusedError(
            f"GitHub gave back another text for the comment {comment.url} than the rule file. "
            "The round was not frozen."
        )
    manifest = Manifest(
        name=rule.name,
        issue=rule.issue,
        comment_id=comment.id,
        comment_url=comment.url,
        frozen_at=comment.created_at,
        body_sha256=sha256_text(comment.body),
        files=files,
        rule=rule,
        slots=make_slots(rule),
    )
    write_atomically(paths.rule, text)
    save_manifest(paths, manifest)
    return manifest


def result_body(manifest: Manifest, verdict: Verdict, read_text: str, notes: str | None) -> str:
    rule = manifest.rule
    act = {"pass": rule.act.on_pass, "fail": rule.act.on_fail, "none": rule.act.on_none}
    lines = [
        f"## Round `{manifest.name}`: {verdict.result}",
        "",
        f"The rule was frozen at {manifest.frozen_at}: {manifest.comment_url}",
        f"The verdict was decided at {verdict.decided_at} by code, from that rule.",
        f"Measured commit: {manifest.commit or 'none, no slot was started'}",
        "",
        "**Reasons**",
        *[f"- {reason}" for reason in verdict.reasons],
        "",
        f"**What happens now ({verdict.result}).** {act[verdict.result]}",
        "",
        "**Metrics the reader printed**",
        *[f"- {metric}: {value}" for metric, value in verdict.metrics.items()],
        "",
        "**What the reader printed**",
        "",
        "```",
        read_text.rstrip(),
        "```",
    ]
    if notes:
        lines += ["", "**Notes**", "", notes.strip()]
    return "\n".join(lines) + "\n"


def post_result(name: str, notes_file: Path | None, sources: Sequence[Path] = ()) -> str:
    paths = RoundPaths(name)
    manifest = load_manifest(paths)
    verdict = load_verdict(paths)
    if verdict is None:
        raise RefusedError(
            f"Round {name} has no verdict to post. "
            f"Read it first: python -m devgates.round read {name}."
        )
    if paths.posted.is_file():
        raise RefusedError(
            f"The result of round {name} is posted already: {paths.posted.read_text().strip()}."
        )
    read_text = paths.read_text.read_text(encoding="utf-8") if paths.read_text.is_file() else ""
    notes = notes_file.read_text(encoding="utf-8") if notes_file is not None else None
    write_atomically(paths.result, result_body(manifest, verdict, read_text, notes))
    records = [path for path in (paths.rule, paths.read_text, paths.verdict) if path.is_file()]
    printed = post_text(manifest.issue, paths.result, [*records, *sources]).strip()
    printed = printed or "gh printed no URL"
    write_atomically(paths.posted, printed + "\n")
    return printed


def status_text(name: str) -> str:
    paths = RoundPaths(name)
    manifest = load_manifest(paths)
    lines = [
        f"Round {name} (issue #{manifest.issue}), rule frozen at {manifest.frozen_at}",
        f"Rule comment: {manifest.comment_url}",
        f"Measured commit: {manifest.commit or 'none yet, no start has run'}",
    ]
    for slot in manifest.slots:
        exit_code = "" if slot.exit_code is None else f", exit code {slot.exit_code}"
        runs = f", runs {' '.join(slot.run_ids)}" if slot.run_ids else ""
        lines.append(f"  {slot.id}: {slot.state.value}{exit_code}{runs}")
    verdict = load_verdict(paths)
    lines.append(describe_verdict(verdict) if verdict else "No verdict yet.")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m devgates.round")
    commands = parser.add_subparsers(dest="command", required=True)
    freeze_parser = commands.add_parser("freeze", help="Freeze a rule on its issue.")
    freeze_parser.add_argument("rule", type=Path)
    freeze_parser.add_argument("--source", type=Path, action="append", default=[])
    start_parser = commands.add_parser("start", help="Run the slots of a frozen round.")
    start_parser.add_argument("name")
    start_parser.add_argument("--checkout", type=Path, required=True)
    for name in ("read", "status"):
        commands.add_parser(name).add_argument("name")
    post_parser = commands.add_parser("post", help="Post the verdict on the issue.")
    post_parser.add_argument("name")
    post_parser.add_argument("--notes", type=Path)
    post_parser.add_argument("--source", type=Path, action="append", default=[])
    return parser


def run_command(arguments: argparse.Namespace, lookup: RunLookup | None) -> int:
    if arguments.command == "freeze":
        manifest = freeze(arguments.rule, arguments.source)
        say(f"Frozen round {manifest.name} on issue #{manifest.issue}: {manifest.comment_url}")
        say(
            f"{len(manifest.slots)} slots. Start them with: python -m devgates.round start "
            f"{manifest.name} --checkout <folder>"
        )
        return 0
    if arguments.command == "start":
        result = start_round(arguments.name, arguments.checkout.resolve(), lookup)
        say(
            f"Round {arguments.name}: {result.done} done, {result.pending} pending, "
            f"{result.lost} lost."
        )
        if result.stopped:
            say(result.stopped)
            return STOPPED_EARLY if result.pending else 0
        return 0
    if arguments.command == "read":
        verdict, stored = read_round(arguments.name, lookup)
        say(describe_verdict(verdict))
        if not stored:
            say("Not stored: slots are not finished, so the round can still go on.")
            return STOPPED_EARLY
        return 0
    if arguments.command == "post":
        say("Posted: " + post_result(arguments.name, arguments.notes, arguments.source))
        return 0
    say(status_text(arguments.name))
    return 0


def main(argv: Sequence[str] | None = None, lookup: RunLookup | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    try:
        return run_command(arguments, lookup)
    except (RefusedError, GhError, MuninnError, FlowError, PostRefusedError) as error:
        sys.stderr.write(f"{error}\n")
        return REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
