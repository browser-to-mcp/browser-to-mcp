"""Use the same controlled websites as the release tests."""

import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parents[3] / "tests"
for fixtures in ("builder", "evaluation"):
    sys.path.insert(0, str(TESTS / fixtures))
