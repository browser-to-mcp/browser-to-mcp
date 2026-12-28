"""Guard the narrow docs-only path and the full test matrix."""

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


@pytest.mark.parametrize(
    ("diagnostic", "retry_status", "checks", "passes"),
    [
        ("", 0, 1, True),
        ("chromium_dependencies", 0, 2, True),
        ("chromium_dependencies", 1, 2, False),
        ("chromium_sandbox", 0, 1, False),
        ("chromium_startup", 0, 1, False),
    ],
)
def test_only_missing_libraries_trigger_a_recheck(
    tmp_path, diagnostic, retry_status, checks, passes
):
    workflow = Path(__file__).parents[1] / ".github/workflows/test.yml"
    steps = yaml.safe_load(workflow.read_text())["jobs"]["tests"]["steps"]
    check = next(step for step in steps if step.get("name") == "Verify sandboxed Chromium starts")
    assert check["shell"] == "bash"  # Actions enables pipefail for explicit bash.
    stub = """
    uv() {
        echo "$*" >> "$RUNNER_TEMP/calls"
        if [[ "$2" = playwright ]]; then
            touch "$RUNNER_TEMP/installed"
        elif [[ -f "$RUNNER_TEMP/installed" ]]; then
            return "$RETRY_STATUS"
        elif [[ -n "$DIAGNOSTIC" ]]; then
            echo "$DIAGNOSTIC — failed" >&2
            return 1
        fi
    }
    """
    result = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", stub + check["run"]],
        env={
            "RUNNER_TEMP": str(tmp_path),
            "DIAGNOSTIC": diagnostic,
            "RETRY_STATUS": str(retry_status),
        },
    )
    assert (result.returncode == 0) is passes
    probe = "run python scripts/check_chromium_sandbox.py"
    expected = [probe] if checks == 1 else [probe, "run playwright install-deps chromium", probe]
    assert (tmp_path / "calls").read_text().splitlines() == expected
