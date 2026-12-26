"""Check count, identity and scope evidence separately from the workflow payload."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from record_site import contract, expected, write_contract

from browser_to_mcp.cli import run
from browser_to_mcp.replay import PlaywrightReplayEngine, WorkflowExecutionError, replay_workflow


@pytest.mark.parametrize(
    "case,inspected", [("duplicate", 4), ("same_title", 3), ("late", 3), ("repriced", 3)]
)
def test_identity_and_delayed_required_cells(records_site, tmp_path, case, inspected):
    loaded = write_contract(tmp_path / "records.yaml", contract(records_site.base))
    outcome = asyncio.run(replay_workflow(loaded, ["case=" + case]))
    report = outcome.verification["products"]
    assert report.inspected == report.valid_matches == inspected
    assert report.unique_records == report.returned == 3
    assert report.request_satisfied and report.source_exhausted is None
    assert report.scope == "first_page" and report.stage == "execution"
    if case in {"late", "repriced"}:
        assert outcome.outputs["products"] == expected(records_site.base)


@pytest.mark.parametrize(
    "case", ["conflict", "hidden", "missing", "unmarked", "bad_number", "frame"]
)
def test_failure_does_not_claim_an_empty_result(records_site, tmp_path, case):
    loaded = write_contract(
        tmp_path / "records.yaml", contract(records_site.base, allow_empty=True)
    )
    with pytest.raises(WorkflowExecutionError) as error:
        asyncio.run(replay_workflow(loaded, ["case=" + case]))
    report = error.value.verification["products"]
    assert report.evidence == "unknown" and report.returned == 0
    assert report.request_satisfied is None and report.source_exhausted is None
    assert report.conflicts == (1 if case == "conflict" else None)
    if case == "frame":
        assert report.stop_reason == "blocked"
    assert "PRIVATE" not in report.model_dump_json()


def test_cli_distinguishes_empty_marker_from_missing_listing(records_site, tmp_path, capsys):
    path = tmp_path / "records.yaml"
    write_contract(path, contract(records_site.base, allow_empty=True))
    for case in ("empty", "unmarked"):
        code = run(["replay", str(path), "--input", "case=" + case, "--trace-dir", str(tmp_path)])
        output = capsys.readouterr()
        result = json.loads(output.err if code else output.out)
        report = result["verification"]["products"]
        assert report["evidence"] == ("unknown" if case == "unmarked" else "empty_marker")
        assert report["returned"] == 0
        assert bool(code) == (case == "unmarked")


@pytest.mark.parametrize("case,reason", [("frame", "blocked"), ("conflict", "conflict")])
@pytest.mark.parametrize("persist", [True, False])
def test_failed_previews_keep_the_stage_and_cause(records_site, tmp_path, case, reason, persist):
    loaded = write_contract(tmp_path / "records.yaml", contract(records_site.base))
    traces = tmp_path / "traces" if persist else None
    with pytest.raises(WorkflowExecutionError) as caught:
        asyncio.run(replay_workflow(loaded, ["case=" + case], traces, draft_preview=True))
    report = caught.value.verification["products"]
    assert report.stage == "preview" and report.evidence == "unknown"
    assert report.stop_reason == reason and report.returned == 0
    assert report.request_satisfied is report.source_exhausted is None
    if persist:
        trace = json.loads(Path(caught.value.trace_path).read_text())
        assert not trace["outputs"] and trace["status"] == "failed"
        assert trace["verification"]["products"] == report.model_dump()
    else:
        assert caught.value.trace_path is None


@pytest.mark.parametrize("error", [PlaywrightTimeoutError, RuntimeError, asyncio.CancelledError])
def test_interrupted_preview_never_counts_as_execution(tmp_path, monkeypatch, error):
    loaded = write_contract(tmp_path / "records.yaml", contract("http://127.0.0.1:1"))
    monkeypatch.setattr(PlaywrightReplayEngine, "run", AsyncMock(side_effect=error("PRIVATE")))
    cancelled = error is asyncio.CancelledError
    traces = tmp_path / "traces"
    with pytest.raises(asyncio.CancelledError if cancelled else WorkflowExecutionError):
        asyncio.run(replay_workflow(loaded, ["case=full"], traces, draft_preview=True))
    [path] = traces.glob("*.json")
    trace = json.loads(path.read_text())
    report = trace["verification"]["products"]
    assert trace["status"] == "failed" and report["stage"] == "preview"
    assert report["stop_reason"] == ("cancelled" if cancelled else "failed")
    assert report["request_satisfied"] is None and report["evidence"] == "unknown"
    assert "PRIVATE" not in json.dumps(report)
