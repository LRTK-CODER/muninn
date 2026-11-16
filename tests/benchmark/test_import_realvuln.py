import hashlib
import json
from pathlib import Path

import pytest

from benchmark_support import git
from benchmarks.scoring.import_realvuln import (
    FRAMEWORKS,
    MODELS,
    ImportFailedError,
    import_group,
    main,
    plan_group,
)
from benchmarks.scoring.vulnerabilities import load_vulnerability_cases

LETTERS = "abcde"
EXTRA = "vc-other-model-django-a"


def ground_truth(repo_id: str, *, vulnerable: int = 2, safe: int = 1, unsettled: int = 1) -> str:
    entries = [
        {
            "id": f"{repo_id}-{n}",
            "is_vulnerable": kind != "safe",
            "scoring": "non_scoring" if kind == "unsettled" else "scored",
            "acceptable_cwes": ["CWE-89"],
            "file": "app.py",
            "location": {"start_line": n, "end_line": n},
        }
        for n, kind in enumerate(
            ["vulnerable"] * vulnerable + ["safe"] * safe + ["unsettled"] * unsettled
        )
    ]
    raw = {
        "repo_id": repo_id,
        "repo_url": f"https://example.invalid/{repo_id}",
        "commit_sha": "c" * 40,
        "authorship_model": None,
        "findings": entries,
    }
    return json.dumps(raw, indent=2)


def generated_app(model_number: int, framework: str, letter: str) -> str:
    return f"vc-m{model_number}-{framework}-{letter}"


def dev_ids() -> list[str]:
    return [
        generated_app(number, framework, LETTERS[number - 1])
        for number in range(1, 5)
        for framework in FRAMEWORKS
    ]


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    root = tmp_path / "realvuln"
    repos: dict[str, dict[str, object]] = {}
    for number, model in enumerate(MODELS, 1):
        for framework in FRAMEWORKS:
            for letter in reversed(LETTERS):
                repos[generated_app(number, framework, letter)] = {
                    "language": "python",
                    "framework": framework,
                    "authorship": "llm_generated",
                    "authorship_model": model,
                    "repo_url": "ignored",
                }
    repos[EXTRA] = {
        "language": "python",
        "framework": "django",
        "authorship": "llm_generated",
        "authorship_model": "Some Other Model",
    }
    repos["vc-human-python"] = {
        "language": "python",
        "framework": "django",
        "authorship": "human_authored",
        "authorship_model": None,
    }
    repos["vc-java"] = {
        "language": "java",
        "framework": None,
        "authorship": "llm_generated",
        "authorship_model": MODELS[0],
    }
    repos["vc-flask"] = {
        "language": "python",
        "framework": "flask",
        "authorship": "llm_generated",
        "authorship_model": MODELS[0],
    }
    root.mkdir()
    (root / "benchmark-manifest.json").write_text(json.dumps({"extra": 1, "repos": repos}))
    for repo_id in [*repos, "realvuln-vampi"]:
        folder = root / "ground-truth" / repo_id
        folder.mkdir(parents=True)
        (folder / "ground-truth.json").write_text(ground_truth(repo_id) + "\r\n")
    git(root, "init", "--quiet", "--initial-branch", "trunk")
    git(root, "add", "--all")
    git(root, "commit", "--quiet", "--message", "realvuln")
    return root


def folder(root: Path, answer_set: str) -> Path:
    return root / answer_set / "vulnerabilities"


def source_of(checkout: Path, repo_id: str) -> Path:
    return checkout / "ground-truth" / repo_id / "ground-truth.json"


def test_dev_takes_the_kth_django_and_fastapi_app_of_model_k(
    checkout: Path, tmp_path: Path
) -> None:
    root = tmp_path / "benchmarks"

    import_group(checkout, root, "dev")

    assert sorted(
        path.stem for path in folder(root, "dev").glob("*.json") if path.stem != "PROVENANCE"
    ) == sorted(dev_ids())


def test_the_split_ignores_the_order_the_manifest_lists_apps_in(checkout: Path) -> None:
    assert [item.repo_id for item in plan_group(checkout, "dev")] == dev_ids()


def test_holdout_is_every_other_generated_python_app_numbered_by_repo_id(
    checkout: Path, tmp_path: Path
) -> None:
    root = tmp_path / "benchmarks"
    rest = sorted(
        {
            generated_app(number, framework, letter)
            for number in range(1, 5)
            for framework in FRAMEWORKS
            for letter in LETTERS
        }
        - set(dev_ids())
        | {EXTRA, "vc-flask"}
    )

    imported = import_group(checkout, root, "holdout")

    assert len(imported) == 34
    names = sorted(path.name for path in folder(root, "holdout").glob("h*.json"))
    assert names == [f"h{n:02d}.json" for n in range(1, 35)]
    for number, repo_id in enumerate(rest, 1):
        copied = (folder(root, "holdout") / f"h{number:02d}.json").read_bytes()
        assert copied == source_of(checkout, repo_id).read_bytes()


def test_dev_and_holdout_together_hold_each_generated_python_app_once(
    checkout: Path,
) -> None:
    planned = [item.repo_id for group in ("dev", "holdout") for item in plan_group(checkout, group)]

    assert len(planned) == len(set(planned)) == 42
    assert not {"vc-human-python", "vc-java", "realvuln-vampi"} & set(planned)


def test_files_are_copied_byte_for_byte(checkout: Path, tmp_path: Path) -> None:
    root = tmp_path / "benchmarks"

    import_group(checkout, root, "dev")

    for repo_id in dev_ids():
        copied = (folder(root, "dev") / f"{repo_id}.json").read_bytes()
        assert copied == source_of(checkout, repo_id).read_bytes()
        assert copied.endswith(b"\r\n")


def test_vampi_is_the_dev_case_named_vampi(checkout: Path, tmp_path: Path) -> None:
    root = tmp_path / "benchmarks"

    import_group(checkout, root, "vampi")

    assert [
        path.name for path in folder(root, "dev").iterdir() if path.name != "PROVENANCE.json"
    ] == ["vampi.json"]
    assert (folder(root, "dev") / "vampi.json").read_bytes() == source_of(
        checkout, "realvuln-vampi"
    ).read_bytes()
    assert not folder(root, "holdout").exists()


def test_provenance_records_the_commit_hashes_and_entry_counts(
    checkout: Path, tmp_path: Path
) -> None:
    root = tmp_path / "benchmarks"

    import_group(checkout, root, "vampi")

    recorded = json.loads((folder(root, "dev") / "PROVENANCE.json").read_text())
    assert recorded == {
        "files": {
            "vampi.json": {
                "realvuln_commit": git(checkout, "rev-parse", "HEAD"),
                "sha256": hashlib.sha256(
                    source_of(checkout, "realvuln-vampi").read_bytes()
                ).hexdigest(),
                "entries": {"vulnerable": 2, "safe": 1, "non_scoring": 1},
            }
        }
    }


def test_provenance_is_merged_with_what_an_earlier_import_recorded(
    checkout: Path, tmp_path: Path
) -> None:
    root = tmp_path / "benchmarks"
    import_group(checkout, root, "vampi")

    import_group(checkout, root, "dev")
    import_group(checkout, root, "dev")

    recorded = json.loads((folder(root, "dev") / "PROVENANCE.json").read_text())
    assert list(recorded["files"]) == sorted(["vampi.json", *(f"{i}.json" for i in dev_ids())])


def test_a_group_from_another_realvuln_commit_than_either_set_is_refused(
    checkout: Path, tmp_path: Path
) -> None:
    root = tmp_path / "benchmarks"
    import_group(checkout, root, "dev")
    (checkout / "NEWS").write_text("next release\n")
    git(checkout, "add", "NEWS")
    git(checkout, "commit", "--quiet", "--message", "next")

    with pytest.raises(ImportFailedError, match="import every group from that commit"):
        import_group(checkout, root, "holdout")
    assert not folder(root, "holdout").exists()


def test_imported_files_load_as_cases_of_their_set(checkout: Path, tmp_path: Path) -> None:
    root = tmp_path / "benchmarks"
    import_group(checkout, root, "dev")
    import_group(checkout, root, "holdout")

    assert sorted(case.id for case in load_vulnerability_cases(root, "dev")) == sorted(dev_ids())
    assert len(load_vulnerability_cases(root, "holdout")) == 34


def test_an_import_with_a_different_file_already_in_place_is_refused(
    checkout: Path, tmp_path: Path
) -> None:
    root = tmp_path / "benchmarks"
    folder(root, "dev").mkdir(parents=True)
    (folder(root, "dev") / "vampi.json").write_text("{}")

    with pytest.raises(ImportFailedError, match="different file is already imported"):
        import_group(checkout, root, "vampi")


def test_a_file_that_does_not_follow_the_format_stops_the_import_before_any_copy(
    checkout: Path, tmp_path: Path
) -> None:
    root = tmp_path / "benchmarks"
    bad = json.loads(source_of(checkout, dev_ids()[3]).read_text())
    bad["findings"][0]["scoring"] = "maybe"
    source_of(checkout, dev_ids()[3]).write_text(json.dumps(bad))
    git(checkout, "commit", "--quiet", "--all", "--message", "break one")

    with pytest.raises(ImportFailedError, match="does not follow the answer format"):
        import_group(checkout, root, "dev")

    assert not (root / "dev").exists()


def test_a_chosen_file_with_uncommitted_changes_is_refused(checkout: Path, tmp_path: Path) -> None:
    source_of(checkout, "realvuln-vampi").write_text(ground_truth("changed"))

    with pytest.raises(ImportFailedError, match="uncommitted changes"):
        import_group(checkout, tmp_path / "benchmarks", "vampi")


def test_a_checkout_that_is_not_a_git_repository_is_refused(checkout: Path, tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    (plain / "ground-truth" / "realvuln-vampi").mkdir(parents=True)
    (plain / "ground-truth" / "realvuln-vampi" / "ground-truth.json").write_text(ground_truth("v"))

    with pytest.raises(ImportFailedError, match="not a git repository"):
        import_group(plain, tmp_path / "benchmarks", "vampi")


def test_a_missing_ground_truth_file_is_refused(checkout: Path, tmp_path: Path) -> None:
    source_of(checkout, "realvuln-vampi").unlink()
    git(checkout, "commit", "--quiet", "--all", "--message", "drop")

    with pytest.raises(ImportFailedError, match="vampi: no ground-truth file"):
        import_group(checkout, tmp_path / "benchmarks", "vampi")


def test_a_manifest_with_too_few_apps_for_the_split_is_refused(
    checkout: Path, tmp_path: Path
) -> None:
    manifest = json.loads((checkout / "benchmark-manifest.json").read_text())
    del manifest["repos"][generated_app(4, "fastapi", "e")]
    del manifest["repos"][generated_app(4, "fastapi", "d")]
    (checkout / "benchmark-manifest.json").write_text(json.dumps(manifest))

    with pytest.raises(ImportFailedError, match=r"model 4 \(Kimi K2\.6\) has 3 fastapi app"):
        import_group(checkout, tmp_path / "benchmarks", "dev")


def test_a_missing_manifest_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ImportFailedError, match=r"cannot read benchmark-manifest\.json"):
        plan_group(tmp_path, "dev")


def test_the_command_prints_counts_and_no_name_of_a_holdout_app(
    checkout: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "benchmarks"

    status = main([str(checkout), str(root), "--group", "holdout"])

    output = capsys.readouterr()
    assert status == 0
    assert output.out.splitlines() == [
        f"Imported 34 file(s) into {folder(root, 'holdout')}: "
        "68 vulnerable, 34 safe, 34 non-scoring entries"
    ]
    assert "vc-" not in output.out + output.err
    assert "CWE" not in output.out + output.err


def test_the_command_prints_counts_per_dev_file(
    checkout: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status = main([str(checkout), str(tmp_path / "benchmarks"), "--group", "vampi"])

    assert status == 0
    assert capsys.readouterr().out.splitlines()[0] == "vampi: 2 vulnerable, 1 safe, 1 non-scoring"


def test_the_command_reports_a_failure_on_stderr(
    checkout: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source_of(checkout, "realvuln-vampi").unlink()
    git(checkout, "commit", "--quiet", "--all", "--message", "drop")

    status = main([str(checkout), str(tmp_path / "benchmarks"), "--group", "vampi"])

    output = capsys.readouterr()
    assert status == 1
    assert output.out == ""
    assert "error: vampi: no ground-truth file" in output.err


def test_a_group_is_required_and_must_be_known(checkout: Path, tmp_path: Path) -> None:
    for arguments in ([], ["--group", "test"]):
        with pytest.raises(SystemExit) as stopped:
            main([str(checkout), str(tmp_path), *arguments])
        assert stopped.value.code == 2
