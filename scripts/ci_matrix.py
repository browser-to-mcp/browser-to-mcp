"""Choose pytest groups for GitHub Actions without importing project dependencies."""

import json
import os
import subprocess
from pathlib import PurePosixPath

# Keep session-scoped measurements for each 90-call journey on a single runner.
CATALOG = "tests/release/test_catalog_journey.py"
GROUPS = {
    "builder": ["tests/builder", "tests/interface", "tests/jobs"],
    "evaluation": ["tests/evaluation", "tests/library"],
    "journey": ["tests/authoring", "tests/paging", "tests/recorder"],
}


def select_groups(changes: list[str]) -> dict[str, list[str]]:
    paths = [PurePosixPath(name) for name in changes]
    if paths and all(path.suffix == ".md" and str(path.parent) in {".", "docs"} for path in paths):
        return {"docs": ["tests/test_demo_docs.py", "tests/test_outputs.py"]}

    # Discover unassigned tests by default, including new top-level directories.
    assigned = [path for group in GROUPS.values() for path in group]
    return {
        "core": ["tests", "--ignore=tests/release", *(f"--ignore={p}" for p in assigned)],
        **GROUPS,
        "search": ["tests/release", f"--ignore={CATALOG}"],
        "catalog": [CATALOG],
    }


def changed_files(base: str) -> list[str]:
    if not base:  # Push to main
        return []
    # Compare the PR merge tree to its base. Include both ends of renames.
    diff = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", base, "HEAD", "--"],
        capture_output=True,
    )
    if diff.returncode:
        return []  # Unknown changes must run the full suite.
    return os.fsdecode(diff.stdout).split("\0")[:-1]


if __name__ == "__main__":
    groups = select_groups(changed_files(os.environ.get("PR_BASE", "")))
    matrix = [{"name": name, "args": " ".join(paths)} for name, paths in groups.items()]
    print("matrix=" + json.dumps({"include": matrix}))
