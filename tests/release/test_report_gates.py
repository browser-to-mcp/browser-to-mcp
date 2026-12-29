"""Exercise the actual report teardown, including failed-report retention."""

import json
import runpy
from pathlib import Path

import pytest
from pilot_report import summarize


def complete_matrix():
    layouts = ("books", "laptops", "clothing")
    return {
        "builds": [
            dict(layout=layout, attempt=i, matched=True, seconds=600, worker_model_requests=0)
            for layout in layouts
            for i in range(1, 4)
        ],
        "runs": [
            dict(
                layout=layout,
                case=case,
                attempt=i,
                matched=True,
                seconds=10,
                run_id=f"{layout}-{case}-{i}",
                browser_seconds=3,
                usage=dict(local_browser_launches=1, hosted_browser_requests=0, model_requests=0),
            )
            for layout in layouts
            for case in ("full", "limited", "empty")
            for i in range(1, 11)
        ],
        "journeys": [dict(layout=layout, matched=True) for layout in layouts],
    }


@pytest.mark.parametrize(
    "failure",
    [
        None,
        "controlled_first_result",
        "controlled_latency",
        "controlled_correctness",
        "controlled_creation",
        "complete_journeys",
        "controlled_usage",
    ],
)
def test_report_enforces_gates_after_saving_evidence(
    tmp_path, tmp_path_factory, monkeypatch, failure
):
    path = tmp_path / "report.json"
    monkeypatch.setenv("BROWSER_TO_MCP_RELEASE_REPORT", str(path))
    fixture = runpy.run_path(str(Path(__file__).with_name("conftest.py")))["release_report"]
    teardown = fixture.__wrapped__(tmp_path_factory)
    report, _ = next(teardown)
    report.update(complete_matrix())
    if failure == "controlled_first_result":
        for build in report["builds"][:2]:
            build["seconds"] = 600.01
    elif failure == "controlled_latency":
        for run in report["runs"][:5]:
            run["seconds"] = 10.01
    elif failure == "controlled_correctness":
        report["runs"][0]["matched"] = False
    elif failure == "controlled_creation":
        for build in report["builds"][:2]:
            build["matched"] = False
    elif failure == "complete_journeys":
        report["journeys"][0]["matched"] = False
    elif failure == "controlled_usage":
        report["runs"][0]["usage"] = None
    if failure:
        with pytest.raises(pytest.fail.Exception, match=failure):
            next(teardown)
    else:
        with pytest.raises(StopIteration):
            next(teardown)
    saved = json.loads(path.read_text())
    assert (
        saved["gates"][failure] is False
        if failure
        else all(value is True for value in saved["gates"].values() if isinstance(value, bool))
    )
    assert saved["runs"] == report["runs"]
    failed = int(failure == "controlled_correctness")
    assert saved["replay_summary"] == {
        "requested": 90,
        "attempted": 90,
        "passed": 90 - failed,
        "failed": failed,
        "missing": 0,
        "total_seconds": 900.05 if failure == "controlled_latency" else 900,
    }
    for gate in ("human_baseline_and_newcomer", "repeat_use"):
        assert saved["gates"][gate].startswith("pending")
        assert "#66" in saved["gates"][gate]
    assert saved["gates"]["release"].startswith("pending")


@pytest.mark.parametrize(
    ("runs", "passed", "failed", "total_seconds"),
    [
        ([], 0, 0, 0),
        ([{"matched": True, "seconds": 0.1}, {"matched": False, "seconds": 0.2}], 1, 1, 0.3),
    ],
)
def test_incomplete_catalog_report_separates_missing_calls_from_failures(
    tmp_path, tmp_path_factory, monkeypatch, runs, passed, failed, total_seconds
):
    path = tmp_path / "catalog.json"
    monkeypatch.setenv("BROWSER_TO_MCP_CATALOG_REPORT", str(path))
    fixture = runpy.run_path(str(Path(__file__).with_name("conftest.py")))["shared_catalog_report"]
    teardown = fixture.__wrapped__(tmp_path_factory)
    report, _ = next(teardown)
    for i, run in enumerate(runs, start=1):
        run.update(layout="books", case="full", attempt=i)
    report["runs"].extend(runs)
    with pytest.raises(pytest.fail.Exception, match="controlled_correctness"):
        next(teardown)

    saved = json.loads(path.read_text())
    assert saved["runs"] == runs
    assert saved["gates"]["controlled_latency"] is False
    assert saved["replay_summary"] == {
        "requested": 90,
        "attempted": len(runs),
        "passed": passed,
        "failed": failed,
        "missing": 90 - len(runs),
        "total_seconds": total_seconds,
    }


def test_missing_duplicate_and_out_of_range_attempts_cannot_balance_each_other():
    report = complete_matrix()
    report["builds"][1]["attempt"] = 1
    report["runs"][0]["attempt"] = 2
    report["runs"][1]["layout"] = "clothing"
    report["runs"][2]["attempt"] = 11
    report["journeys"][2]["layout"] = "books"
    saved = summarize(report)
    assert saved["matrix"] == {
        "builds": {"missing": 1, "duplicates": 1, "unexpected": 0},
        "runs": {"missing": 2, "duplicates": 1, "unexpected": 1},
    }
    assert saved["replay_summary"]["missing"] == 2
    assert saved["replay_summary"]["failed"] == 0
    assert all(not passed for passed in saved["gates"].values() if isinstance(passed, bool))


@pytest.mark.parametrize(
    "fault", ["unknown", "incomplete", "duplicate_trace", "hosted", "model", "extra_local"]
)
def test_usage_checks_every_call_individually(fault):
    report = complete_matrix()
    a, b = report["runs"][:2]
    if fault == "unknown":
        a.pop("usage")
    elif fault == "incomplete":
        a["usage"].pop("model_requests")
    elif fault == "duplicate_trace":
        b["run_id"] = a["run_id"]
    elif fault == "hosted":
        a["usage"]["hosted_browser_requests"] = 1
    elif fault == "model":
        a["usage"]["model_requests"] = 1
    else:
        a["usage"]["local_browser_launches"] = 2
        b["usage"]["local_browser_launches"] = 0

    saved = summarize(report)
    assert not saved["gates"]["controlled_usage"]
    assert saved["gates"]["controlled_correctness"]
    if fault in ("unknown", "incomplete"):
        usage = saved["replay_usage"]
        assert usage["unknown"] == 1 and usage["measured"] == 89
        assert usage["model_requests"] is usage["hosted_browser_requests"] is None
        assert usage["local_browser_launches"] is None
    elif fault == "extra_local":
        assert saved["replay_usage"]["local_browser_launches"] == 90


def test_layouts_and_cases_keep_separate_latency_and_usage():
    report = complete_matrix()
    for i, run in enumerate(report["runs"]):
        run["seconds"] = i + 1
    saved = summarize(report)
    assert saved["latency_seconds"] == {"median": 45.5, "p95_nearest_rank": 86}
    laptops = saved["by_layout"]["laptops"]
    assert laptops["latency_seconds"] == {"median": 45.5, "p95_nearest_rank": 59}
    assert laptops["cases"]["full"]["latency_seconds"] == {"median": 35.5, "p95_nearest_rank": 40}
    assert laptops["replay_summary"]["passed"] == 30
    assert laptops["replay_usage"] == dict(
        measured=30,
        unknown=0,
        local_browser_launches=30,
        hosted_browser_requests=0,
        model_requests=0,
        browser_seconds=90,
    )
    assert laptops["build_summary"] == dict(
        requested=3,
        attempted=3,
        passed=3,
        failed=0,
        missing=0,
        total_seconds=1800,
        within_10_minutes=3,
        worker_model_requests=0,
    )
    assert saved["replay_usage"]["browser_seconds"] == 270
    assert saved["gates"]["controlled_usage"]
