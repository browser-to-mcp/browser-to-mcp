import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pilot_report import summarize

from browser_to_mcp.evaluation.service import _source_version

sys.path.insert(0, str(Path(__file__).parents[1] / "builder"))


@pytest.fixture(autouse=True)
def no_live_provider(monkeypatch):
    for name in os.environ:
        if name.startswith(("BROWSER_TO_MCP_MODEL_", "BROWSER_TO_MCP_OPENAI_")) or name in {
            "BROWSER_TO_MCP_PROVIDER",
            "OPENAI_API_KEY",
        }:
            monkeypatch.delenv(name)


@pytest.fixture(scope="session")
def release_report(tmp_path_factory):
    yield from measured_report(tmp_path_factory, "BROWSER_TO_MCP_RELEASE_REPORT", "search")


@pytest.fixture(scope="session")
def shared_catalog_report(tmp_path_factory):
    yield from measured_report(tmp_path_factory, "BROWSER_TO_MCP_CATALOG_REPORT", "collect_catalog")


def measured_report(tmp_path_factory, variable, interface):
    destination = os.environ.get(variable)
    path = Path(destination) if destination else tmp_path_factory.mktemp("release") / "report.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        pytest.fail("Choose a new report path; keep earlier attempts for review.")
    report = {
        "kind": "controlled three-layout creation-to-published-MCP journey",
        "interface": interface,
        "started_at": datetime.now(UTC).isoformat(),
        "source": _source_version().model_dump(mode="json"),
        "proposal_source": "fixed protocol replies; no actual model inference",
        "client": "Python MCP SDK over STDIO; not a native assistant client",
        "timing": (
            "In runs, seconds covers the full MCP call and test checks. "
            "browser_seconds measures engine replay time, including validation and trace work."
        ),
        "installation_seconds": None,
        "manual_baseline_seconds": None,
        "newcomer_seconds": None,
        "repeat_users": None,
        "external_client_tokens": None,
        "external_client_cost_usd": None,
        "local_compute_cost_usd": None,
        "live_trials": "separate opt-in evidence; not part of this controlled result",
        "builds": [],
        "runs": [],
        "refusals": [],
        "cleanup": [],
        "journeys": [],
    }
    try:
        yield report, path
    finally:
        report["finished_at"] = datetime.now(UTC).isoformat()
        report.update(summarize(report))
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        failed = [name for name, passed in report["gates"].items() if passed is False]
        if failed:
            pytest.fail("Controlled release gates failed: " + ", ".join(failed))
