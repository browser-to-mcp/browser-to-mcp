"""Guard the narrow docs-only path and the full test matrix."""

import os
import runpy
import subprocess
from pathlib import Path

import pytest
import yaml

PLAN = runpy.run_path(str(Path(__file__).parents[1] / "scripts" / "ci_matrix.py"))
select_groups = PLAN["select_groups"]


def test_markdown_only_pr_runs_documented_examples():
    groups = select_groups(["docs/README.md", "docs/WORKFLOWS.md"])
    assert groups == {"docs": ["tests/test_demo_docs.py", "tests/test_outputs.py"]}


@pytest.mark.parametrize(
    "changes",
    [
        [],
        ["README.md"],
        ["docs/unknown.md"],
        ["UNKNOWN.md"],
        ["docs/README.md", "packages/cli/src/index.ts"],
        ["README.md", "src/browser_to_mcp/cli.py"],
        ["docs/nested/example.md"],
        [".github/workflows/test.yml"],
        ["tests/fixture.md"],
        ["docs/diagram.svg"],
    ],
)
def test_unclassified_or_mixed_changes_keep_all_groups(changes):
    assert set(select_groups(changes)) == {
        "core",
        "builder",
        "retrieval",
        "evaluation",
        "journey",
        "paging",
        "search",
        "catalog",
    }


def owners(path):
    for name, args in select_groups([]).items():
        excluded = (arg.removeprefix("--ignore=") for arg in args if arg.startswith("--ignore="))
        if any(path.is_relative_to(root) for root in excluded):
            continue
        for target in args:
            if not target.startswith("--") and path.is_relative_to(target):
                yield name


def test_every_test_file_has_exactly_one_group():
    root = Path(__file__).parents[1]
    for path in (root / "tests").rglob("test_*.py"):
        matches = list(owners(path.relative_to(root)))
        assert len(matches) == 1, (path, matches)
    for args in select_groups([]).values():
        for target in args:
            assert (root / target.removeprefix("--ignore=")).exists(), target


@pytest.mark.parametrize(
    ("path", "group"),
    [
        ("tests/builder/test_retrieval.py", "retrieval"),
        ("tests/builder/test_client_creation.py", "journey"),
        ("tests/builder/test_shared_catalog.py", "catalog"),
        ("tests/builder/test_new_listing.py", "builder"),
        ("tests/builder/future/test_example.py", "builder"),
        ("tests/paging/test_future.py", "paging"),
        ("tests/future/test_example.py", "core"),
    ],
)
def test_parallel_groups_keep_new_files_and_isolate_long_reads(path, group):
    assert list(owners(Path(path))) == [group]


def test_session_reports_keep_their_artifact_groups():
    assert list(owners(Path("tests/authoring/test_journey.py"))) == ["journey"]
    assert list(owners(Path("tests/evaluation/test_evaluation.py"))) == ["evaluation"]
    assert list(owners(Path("tests/release/test_release_journey.py"))) == ["search"]
    assert list(owners(Path("tests/release/test_catalog_journey.py"))) == ["catalog"]


@pytest.mark.parametrize(
    ("returncode", "output"),
    [(1, b"docs/README.md\0"), (0, b"docs/README.md\0partial"), (0, b"")],
)
def test_uncertain_diff_runs_all_tests(monkeypatch, returncode, output):
    def diff(command, **kwargs):
        assert "--no-renames" in command
        return subprocess.CompletedProcess(command, returncode, stdout=output)

    monkeypatch.setattr(subprocess, "run", diff)
    assert PLAN["changed_files"]("base") == []


@pytest.mark.parametrize(
    ("scope", "plan", "tests", "npm", "debian", "passes"),
    [
        ("full", "success", "success", "success", "success", True),
        ("docs", "success", "success", "skipped", "skipped", True),
        ("full", "success", "success", "skipped", "success", False),
        ("full", "success", "success", "success", "skipped", False),
        ("full", "success", "failure", "success", "success", False),
        ("full", "success", "success", "cancelled", "success", False),
        ("docs", "failure", "skipped", "skipped", "skipped", False),
        ("docs", "success", "skipped", "skipped", "skipped", False),
        ("", "success", "success", "skipped", "skipped", False),
    ],
)
def test_pytest_gate_requires_planned_results(scope, plan, tests, npm, debian, passes):
    workflow = Path(__file__).parents[1] / ".github/workflows/test.yml"
    gate = yaml.safe_load(workflow.read_text())["jobs"]["pytest"]
    assert gate["name"] == "Pytest"
    assert set(gate["needs"]) == {"plan", "tests", "npm", "debian"}
    result = subprocess.run(
        ["bash", "-e", "-c", gate["steps"][-1]["run"]],
        env={"SCOPE": scope, "PLAN": plan, "TESTS": tests, "NPM": npm, "DEBIAN": debian},
    )
    assert (result.returncode == 0) is passes


def test_npm_and_python_use_the_same_chromium_check_before_testing():
    workflow = Path(__file__).parents[1] / ".github/workflows/test.yml"
    jobs = yaml.safe_load(workflow.read_text())["jobs"]
    for name, command in (("npm", "npm run test:pack"), ("tests", "uv run pytest")):
        steps = jobs[name]["steps"]
        probe = next(step for step in steps if step.get("run") == "bash scripts/ci_chromium.sh")
        tests = next(step for step in steps if step.get("run", "").startswith(command))
        assert steps.index(probe) < steps.index(tests)
        assert all("install-deps" not in step.get("run", "") for step in steps)
        if name == "tests":
            assert probe["if"] == "matrix.name != 'docs'"
        else:
            assert "if" not in probe and "if" not in tests
            assert "PLAYWRIGHT_BROWSERS_PATH" not in probe.get("env", {})
            assert tests["env"]["PLAYWRIGHT_BROWSERS_PATH"] == "${{ runner.temp }}/packed-chromium"


@pytest.mark.parametrize(
    ("diagnostic", "failed_step", "expected", "passes"),
    [
        ("", "", "install probe", True),
        ("chromium_dependencies", "", "install probe repair probe", True),
        ("chromium_dependencies", "repair", "install probe repair", False),
        ("chromium_dependencies", "recheck", "install probe repair probe", False),
        ("chromium_dependencies", "install", "install", False),
        ("chromium_sandbox", "", "install probe", False),
        ("chromium_startup", "", "install probe", False),
        ("chromium_missing", "", "install probe", False),
    ],
)
def test_only_missing_libraries_trigger_a_recheck(
    tmp_path, diagnostic, failed_step, expected, passes
):
    # Execute the actual CI script with a fake uv. A failed command must fail the job.
    script = Path(__file__).parents[1] / "scripts/ci_chromium.sh"
    uv = tmp_path / "uv"
    uv.write_text(
        """#!/usr/bin/env bash
set -eu
case "$*" in
    "run --locked playwright install --only-shell chromium") step=install ;;
    "run --locked playwright install-deps chromium") step=repair ;;
    "run --locked python scripts/check_chromium_sandbox.py") step=probe ;;
    *) exit 2 ;;
esac
echo "$step" >> "$RUNNER_TEMP/calls"
if [[ "$step" == "$FAIL" ]]; then
    exit 1
elif [[ "$step" == repair ]]; then
    touch "$RUNNER_TEMP/installed"
elif [[ "$step" == probe && -f "$RUNNER_TEMP/installed" ]]; then
    [[ "$FAIL" != recheck ]]
elif [[ "$step" == probe && -n "$DIAGNOSTIC" ]]; then
    echo "$DIAGNOSTIC — failed" >&2
    exit 1
fi
"""
    )
    uv.chmod(0o700)
    result = subprocess.run(
        ["bash", str(script)],
        env={
            "PATH": f"{tmp_path}{os.pathsep}{os.defpath}",
            "RUNNER_TEMP": str(tmp_path),
            "DIAGNOSTIC": diagnostic,
            "FAIL": failed_step,
        },
    )
    assert (result.returncode == 0) is passes
    assert (tmp_path / "calls").read_text().splitlines() == expected.split()
