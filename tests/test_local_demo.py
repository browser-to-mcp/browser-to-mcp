"""Check the browser-backed example separately from the documentation tests."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_local_demo_returns_three_unique_products_and_a_trace(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "examples.local_demo", "--trace-dir", str(tmp_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    call = json.loads(result.stdout)
    assert call["workflow"] == "collect_catalog"
    assert call["outputs"]["collection"] == {
        "complete": True,
        "pages_read": 2,
        "stop_reason": "end",
    }
    assert [(p["title"], p["price_text"]) for p in call["outputs"]["products"]] == [
        ("Blue Notebook", "£12.50"),
        ("Green Notebook", "£0.00"),
        ("Red Notebook", "£9.75"),
    ]
    trace = Path(call["trace_path"])
    assert trace.parent.resolve() == tmp_path.resolve()
    assert json.loads(trace.read_text())["status"] == "completed"
