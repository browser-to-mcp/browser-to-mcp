"""Choose pytest groups for GitHub Actions without importing project dependencies."""

import json
import os
import subprocess

# The root README is copied into the npm package. New paths require review
# before they can skip any tests.
DOCS_ONLY = {
    "AGENTS.md",
    "CHANGELOG.md",
    "CODE_OF_CONDUCT.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "docs/AUTHORING.md",
    "docs/README.md",
    "docs/TOOL_LIBRARY.md",
    "docs/WORKFLOWS.md",
}

# Keep session-scoped measurements for each 90-call journey on a single runner.
CATALOG = "tests/release/test_catalog_journey.py"
SHARED_CATALOG = "tests/builder/test_shared_catalog.py"
# Balance whole files using CI JUnit times. Keep each report with its original group.
# Anything outside these directories (including interface and jobs) runs in core.
PARTITIONED = ("builder", "evaluation", "library", "authoring", "paging", "recorder", "release")


def select_groups(changes: list[str]) -> dict[str, list[str]]:
    if changes and DOCS_ONLY.issuperset(changes):
        return {"docs": ["tests/test_demo_docs.py", "tests/test_outputs.py"]}

    return {
        "core": ["tests", *(f"--ignore=tests/{directory}" for directory in PARTITIONED)],
        "builder": ["tests/builder", f"--ignore={SHARED_CATALOG}"],
        "evaluation": ["tests/evaluation", "tests/library"],
        "journey": ["tests/authoring", "tests/paging"],
        "search": ["tests/release", f"--ignore={CATALOG}"],
        "catalog": [CATALOG, SHARED_CATALOG, "tests/recorder"],
    }


def changed_files(base: str) -> list[str]:
    if not base:  # Push to main
        return []
    # Compare the PR merge tree to its base. Include both ends of renames.
    diff = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", base, "HEAD", "--"],
        capture_output=True,
    )
    if diff.returncode or not diff.stdout.endswith(b"\0"):
        return []  # Unknown changes must run the full suite.
    return os.fsdecode(diff.stdout).split("\0")[:-1]


if __name__ == "__main__":
    groups = select_groups(changed_files(os.environ.get("PR_BASE", "")))
    matrix = [{"name": name, "args": " ".join(paths)} for name, paths in groups.items()]
    print("scope=docs" if set(groups) == {"docs"} else "scope=full")
    print("matrix=" + json.dumps({"include": matrix}))
