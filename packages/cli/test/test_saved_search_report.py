"""Package summaries keep negative controls and unverified reads out of success timing."""

import json
from types import SimpleNamespace

import pytest
from saved_search_report import CONTROLS, LIFECYCLE, RESTARTS, saved_search_report


def sample(seconds, *, outcome="first_page"):
    passed = outcome == "first_page"
    return SimpleNamespace(
        metadata=SimpleNamespace(
            run_id="private-run",
            publication={"version": 1, "tool_id": "private-tool"},
            usage=SimpleNamespace(
                local_browser_launches=1, hosted_browser_requests=0, model_requests=0
            ),
            duration_seconds=seconds,
        ),
        error=None if passed else "private-error",
        verification={"result": SimpleNamespace(stop_reason=outcome, returned=2)},
        outputs={"result": "private-value"},
    )


def record_replays(report):
    for seconds in range(1, RESTARTS + 1):
        report.record("by_name", sample(seconds))
    report.record("by_task", sample(55))
    for case in CONTROLS:
        report.record(case, sample(60, outcome="blocked"))


def test_report_separates_checked_runs_and_omits_private_data(monkeypatch, tmp_path, capsys):
    destination = tmp_path / "reports" / "search.json"
    monkeypatch.setenv("BROWSER_TO_MCP_SAVED_SEARCH_REPORT", str(destination))
    with saved_search_report() as report:
        for step in LIFECYCLE:
            report.checkpoint(step)
        record_replays(report)
    raw = destination.read_text()
    assert "private-" not in raw + capsys.readouterr().out
    data = json.loads(raw)
    assert data["verified_lifecycle"] == list(LIFECYCLE)
    assert data["completed"] and data["by_name"] == {
        "requested": 10,
        "verified": 10,
        "median_seconds": 5.5,
        "p95_seconds": 10,
        "total_seconds": 55,
    }
    assert data["by_task"] == {"lookup_without_page_request": True, "verified": 1}
    assert data["verified_controls"] == list(CONTROLS)
    assert all(r["jobs"] is None for r in data["runs"][-4:])
    assert data["local_compute_cost_usd"] is None
    assert data["verified_replay_usage"] == {
        "local_browser_launches": 15,
        "hosted_browser_requests": 0,
        "model_requests": 0,
    }
    with pytest.raises(FileExistsError), saved_search_report():
        pytest.fail("Overwrote a previous attempt")
    assert destination.read_text() == raw


def test_report_retains_interrupted_checks(monkeypatch, tmp_path):
    path = tmp_path / "incomplete.json"
    monkeypatch.setenv("BROWSER_TO_MCP_SAVED_SEARCH_REPORT", str(path))
    with pytest.raises(RuntimeError), saved_search_report() as report:
        report.checkpoint("private_draft")
        report.record("by_name", sample(1))
        raise RuntimeError("private-error")
    data = json.loads(path.read_text())
    assert not data["completed"] and data["by_name"]["verified"] == 1
    assert data["verified_lifecycle"] == ["private_draft"]
    assert not data["by_task"]["lookup_without_page_request"]
    assert not data["verified_controls"] and "private-error" not in path.read_text()


def test_incomplete_report_is_never_successful(monkeypatch, tmp_path):
    path = tmp_path / "empty.json"
    monkeypatch.setenv("BROWSER_TO_MCP_SAVED_SEARCH_REPORT", str(path))
    with pytest.raises(AssertionError), saved_search_report():
        pass
    data = json.loads(path.read_text())
    assert not data["completed"] and data["by_name"]["median_seconds"] is None
    assert data["by_name"]["p95_seconds"] is None


def test_successful_reads_cannot_hide_an_unchecked_restart(monkeypatch, tmp_path):
    path = tmp_path / "missing-restart.json"
    monkeypatch.setenv("BROWSER_TO_MCP_SAVED_SEARCH_REPORT", str(path))
    with pytest.raises(AssertionError), saved_search_report() as report:
        for step in LIFECYCLE[:-1]:
            report.checkpoint(step)
        record_replays(report)
    data = json.loads(path.read_text())
    assert not data["completed"] and data["by_name"]["verified"] == RESTARTS
    assert "retired_after_restart" not in data["verified_lifecycle"]
