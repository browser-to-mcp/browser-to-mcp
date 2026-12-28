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

# Split by whole files using recent JUnit durations. Only move known files out
# of builder so new tests there are collected without updating this list.
BUILD_JOURNEYS = (
    "tests/builder/test_build.py",
    "tests/builder/test_builder_interfaces.py",
    "tests/builder/test_client_creation.py",
    "tests/builder/test_planner.py",
)
RETRIEVAL = (
    "tests/builder/test_automatic_reads.py",
    "tests/builder/test_initial.py",
    "tests/builder/test_listing_details.py",
    "tests/builder/test_retrieval.py",
)
SHARED_CATALOG = "tests/builder/test_shared_catalog.py"

# Keep the two session-scoped 90-call journeys in their original report groups.
CATALOG = "tests/release/test_catalog_journey.py"
PARTITIONED = (
    "builder",
    "evaluation",
    "library",
    "interface",
    "authoring",
    "paging",
    "recorder",
    "release",
)


def select_groups(changes: list[str]) -> dict[str, list[str]]:
    if changes and DOCS_ONLY.issuperset(changes):
        return {"docs": ["tests/test_demo_docs.py", "tests/test_outputs.py"]}

    moved = (*BUILD_JOURNEYS, *RETRIEVAL, SHARED_CATALOG)
    return {
        "core": ["tests", *(f"--ignore=tests/{directory}" for directory in PARTITIONED)],
        "builder": ["tests/builder", *(f"--ignore={path}" for path in moved)],
        "retrieval": list(RETRIEVAL),
        "evaluation": ["tests/evaluation", "tests/library", "tests/interface"],
        "journey": ["tests/authoring", "tests/recorder", *BUILD_JOURNEYS],
        "paging": ["tests/paging"],
        "search": ["tests/release", f"--ignore={CATALOG}"],
        "catalog": [CATALOG, SHARED_CATALOG],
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
