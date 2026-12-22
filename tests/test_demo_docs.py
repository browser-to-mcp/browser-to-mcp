from __future__ import annotations

import json
import re
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

from browser_to_mcp.cli import build_parser

ROOT = Path(__file__).parents[1]
DEMO_PATH = ROOT / "docs" / "DEMO.md"
WORKFLOW_PATH = ROOT / "workflows" / "hn_search.yaml"
DEMO_SCRIPT = ROOT / "examples" / "mcp_demo.py"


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


def test_demo_documents_every_supported_local_onboarding_command() -> None:
    document = DEMO_PATH.read_text(encoding="utf-8")

    for command in (
        "uv python install 3.11",
        "uv sync --locked --all-groups",
        "uv run playwright install chromium",
        "uv run browser-to-mcp validate workflows/hn_search.yaml",
        "uv run browser-to-mcp dry-run workflows/hn_search.yaml",
        "uv run browser-to-mcp replay workflows/hn_search.yaml",
        "uv run browser-to-mcp server --workflow-dir workflows",
        "uv run python examples/mcp_demo.py --query python --trace-dir traces",
    ):
        assert command in document


def test_demo_mcp_configuration_is_valid_and_matches_the_server_cli() -> None:
    document = DEMO_PATH.read_text(encoding="utf-8")
    [configuration] = re.findall(r"```json\n(.*?)\n```", document, flags=re.DOTALL)

    server = json.loads(configuration)["mcpServers"]["browser-to-mcp"]

    assert server == {
        "command": "uv",
        "args": [
            "run",
            "browser-to-mcp",
            "server",
            "--workflow-dir",
            "workflows",
        ],
        "cwd": "/absolute/path/to/browser-to-mcp",
    }
    namespace = build_parser().parse_args(["server", "--workflow-dir", "workflows"])
    assert namespace.workflow_dir == Path("workflows")


def test_demo_controlled_failure_matches_current_input_validation() -> None:
    document = DEMO_PATH.read_text(encoding="utf-8")

    assert "--input query=" in document
    assert '"category": "input"' in document
    assert '"path": "inputs.query"' in document
    assert WORKFLOW_PATH.exists()


def test_demo_parses_selected_tool_inputs_from_its_schema() -> None:
    namespace = runpy.run_path(str(DEMO_SCRIPT), run_name="mcp_demo_test")
    parse_tool_inputs = namespace["parse_tool_inputs"]
    schema = {
        "properties": {
            "query": {"type": "string"},
            "limit": {"type": "integer"},
            "include_archived": {"type": "boolean"},
        },
        "required": ["query", "limit"],
    }

    assert parse_tool_inputs(
        ["query=python", "limit=5", "include_archived=true"], schema
    ) == {"query": "python", "limit": 5, "include_archived": True}

    with pytest.raises(ValueError, match="Required input 'limit'"):
        parse_tool_inputs(["query=python"], schema)
    with pytest.raises(ValueError, match="not declared"):
        parse_tool_inputs(["unknown=value", "limit=5", "query=python"], schema)
