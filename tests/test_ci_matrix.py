"""Guard the narrow docs-only path and the full test matrix."""

import runpy
from pathlib import Path

import pytest

PLAN = runpy.run_path(str(Path(__file__).parents[1] / "scripts" / "ci_matrix.py"))
select_groups = PLAN["select_groups"]


def test_markdown_only_pr_runs_documented_examples():
    groups = select_groups(["README.md", "docs/WORKFLOWS.md"])
    assert groups == {"docs": ["tests/test_demo_docs.py", "tests/test_outputs.py"]}


@pytest.mark.parametrize(
    "changes",
    [
        [],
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
        "evaluation",
        "journey",
        "search",
        "catalog",
    }


def test_every_test_file_has_exactly_one_group():
    groups = select_groups([])
    root = Path(__file__).parents[1]
    files = {path.relative_to(root) for path in (root / "tests").rglob("test_*.py")}
    files.add(Path("tests/future/test_example.py"))
    for path in files:
        owners = []
        for name, args in groups.items():
            targets = {Path(arg) for arg in args if not arg.startswith("--")}
            excluded = {
                Path(arg.removeprefix("--ignore=")) for arg in args if arg.startswith("--ignore=")
            }
            if any(path.is_relative_to(p) for p in targets) and not any(
                path.is_relative_to(p) for p in excluded
            ):
                owners.append(name)
        assert len(owners) == 1, (path, owners)


def test_session_reports_keep_their_artifact_groups():
    groups = select_groups([])
    assert "tests/authoring" in groups["journey"]
    assert "tests/release" in groups["search"]
    assert "tests/release/test_catalog_journey.py" in groups["catalog"]
