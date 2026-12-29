"""Measure only the controlled attempts, separately for each MCP interface."""

from collections import Counter
from itertools import product
from math import ceil, fsum
from pathlib import Path
from statistics import median

from browser_to_mcp.tracing import WorkflowTrace

LAYOUTS = ("books", "laptops", "clothing")
CASES = ("full", "limited", "empty")
BUILDS = range(1, 4)
REPLAYS = range(1, 11)
LOCAL = {"local_browser_launches": 1, "hosted_browser_requests": 0, "model_requests": 0}


def record_replay(row, trace: WorkflowTrace, result):
    """Only attach measurements after the answer and published version have been checked."""
    meta = trace.metadata
    path = result["trace_path"]
    assert trace.status == "completed" and meta.run_id == Path(path).stem
    row.update(
        matched=True,
        trace_path=path,
        run_id=meta.run_id,
        browser_version=meta.browser_version,
        browser_seconds=result["duration_seconds"],
        usage=meta.usage.model_dump() if meta.usage is not None else None,
    )


def _attempts(rows, expected, fields):
    # A duplicate or out-of-range attempt cannot fill in for a missing check.
    observed = Counter(tuple(row.get(key) for key in fields) for row in rows)
    plan = set(expected)
    passed = sum(row["matched"] for row in rows)
    summary = {
        "requested": len(plan),
        "attempted": len(rows),
        "passed": passed,
        "failed": len(rows) - passed,
        "missing": len(plan - observed.keys()),
        "total_seconds": round(fsum(row["seconds"] for row in rows), 3),
    }
    matrix = {
        "missing": summary["missing"],
        "duplicates": sum(n - 1 for key, n in observed.items() if key in plan),
        "unexpected": sum(n for key, n in observed.items() if key not in plan),
    }
    return summary, matrix


def _measured(run):
    usage = run.get("usage")
    return isinstance(usage, dict) and all(
        type(usage.get(key)) is int and usage[key] >= 0 for key in LOCAL
    )


def _replays(runs, layouts, cases=CASES):
    summary, matrix = _attempts(
        runs, product(layouts, cases, REPLAYS), ("layout", "case", "attempt")
    )
    seconds = sorted(run["seconds"] for run in runs)
    measured = [run for run in runs if _measured(run)]
    complete = bool(measured) and len(measured) == len(runs)
    usage = {
        "measured": len(measured),
        "unknown": len(runs) - len(measured),
        **{key: sum(run["usage"][key] for run in measured) if complete else None for key in LOCAL},
        "browser_seconds": (
            round(fsum(run["browser_seconds"] for run in runs), 3)
            if runs and all(run.get("browser_seconds") is not None for run in runs)
            else None
        ),
    }
    return {
        "replay_summary": summary,
        "latency_seconds": {
            "median": median(seconds) if seconds else None,
            "p95_nearest_rank": seconds[ceil(0.95 * len(seconds)) - 1] if seconds else None,
        },
        "replay_usage": usage,
        "matrix": {"runs": matrix},
    }


def _summary(builds, runs, layouts):
    result = _replays(runs, layouts)
    summary, matrix = _attempts(builds, product(layouts, BUILDS), ("layout", "attempt"))
    summary["within_10_minutes"] = sum(b["matched"] and b["seconds"] <= 600 for b in builds)
    summary["worker_model_requests"] = (
        sum(b["worker_model_requests"] for b in builds)
        if builds and all(b.get("worker_model_requests") is not None for b in builds)
        else None
    )
    result["build_summary"] = summary
    result["matrix"]["builds"] = matrix
    return result


def summarize(report):
    """Keep attempted failures, missing calls and duplicate evidence distinguishable."""
    builds, runs = report["builds"], report["runs"]
    result = _summary(builds, runs, LAYOUTS)
    result["by_layout"] = {}
    for layout in LAYOUTS:
        site_builds = [b for b in builds if b.get("layout") == layout]
        site_runs = [r for r in runs if r.get("layout") == layout]
        site = _summary(site_builds, site_runs, [layout])
        site["cases"] = {
            case: _replays([r for r in site_runs if r.get("case") == case], [layout], [case])
            for case in CASES
        }
        result["by_layout"][layout] = site

    valid_builds = not any(result["matrix"]["builds"].values())
    valid_runs = not any(result["matrix"]["runs"].values())
    ids = [r.get("run_id") for r in runs]
    journeys = report["journeys"]
    result["gates"] = {
        "controlled_creation": valid_builds and result["build_summary"]["passed"] >= 8,
        "controlled_first_result": valid_builds
        and result["build_summary"]["within_10_minutes"] >= 8,
        "controlled_correctness": valid_runs and not result["replay_summary"]["failed"],
        "controlled_latency": valid_runs and result["latency_seconds"]["p95_nearest_rank"] <= 10,
        "controlled_usage": valid_runs
        and all(ids)
        and len(set(ids)) == len(ids)
        and not result["replay_usage"]["unknown"]
        and all(r.get("usage") == LOCAL for r in runs)
        and result["replay_usage"]["browser_seconds"] is not None,
        "complete_journeys": Counter(j.get("layout") for j in journeys) == Counter(LAYOUTS)
        and all(j["matched"] for j in journeys),
        "model_cost": "unmeasured client and local compute costs",
        "live_creation": "pending real-model trials (#66, previously #62)",
        "human_baseline_and_newcomer": "pending (#66)",
        "repeat_use": "pending real users (#66)",
        "release": "pending; controlled checks alone do not complete #66",
    }
    return result
