"""Keep checked package evidence separate from raw traces and live site attempts."""

import json
import math
import os
import statistics
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

RESTARTS = 10
CONTROLS = ("task_denied", "missing_title", "named_denied", "cancelled")
COUNTERS = ("local_browser_launches", "hosted_browser_requests", "model_requests")
LIFECYCLE = (
    "private_draft",
    "approved_selection",
    "same_selection_after_upgrade",
    "retired_selection_rejected",
    "retired_after_restart",
)


@dataclass
class SearchReport:
    lifecycle: list[str] = field(default_factory=list)
    runs: list[dict] = field(default_factory=list)

    def checkpoint(self, step):
        """Keep only known milestones, never a tool ID, path or raw selection."""
        assert step in LIFECYCLE
        self.lifecycle.append(step)

    def record(self, case, trace):
        """Call only after checking outputs, identity, permissions and trace."""
        assert case in ("by_name", "by_task", *CONTROLS)
        meta = trace.metadata
        proof = trace.verification["result"]
        run = {
            "case": case,
            "version": meta.publication["version"],
            "outcome": proof.stop_reason,
            "jobs": proof.returned if trace.error is None else None,
            "seconds": round(meta.duration_seconds, 3),
            **{key: getattr(meta.usage, key) for key in COUNTERS},
        }
        self.runs.append(run)
        print(json.dumps(run))

    def summary(self, completed):
        seconds = sorted(r["seconds"] for r in self.runs if r["case"] == "by_name")
        return {
            "kind": "installed npm package on a local test board",
            "finished_at": datetime.now(UTC).isoformat(),
            "completed": completed,
            "verified_lifecycle": self.lifecycle,
            "timing": "Engine replay time excludes package installation and MCP startup.",
            "by_name": {
                "requested": RESTARTS,
                "verified": len(seconds),
                "median_seconds": statistics.median(seconds) if seconds else None,
                "p95_seconds": seconds[math.ceil(0.95 * len(seconds)) - 1] if seconds else None,
                "total_seconds": round(math.fsum(seconds), 3),
            },
            "by_task": {
                "lookup_without_page_request": "same_selection_after_upgrade" in self.lifecycle,
                "verified": sum(r["case"] == "by_task" for r in self.runs),
            },
            "verified_controls": [r["case"] for r in self.runs if r["case"] in CONTROLS],
            "verified_replay_usage": {k: sum(r[k] for r in self.runs) for k in COUNTERS},
            "local_compute_cost_usd": None,
            "runs": self.runs,
        }


@contextmanager
def saved_search_report():
    destination = os.environ.get("BROWSER_TO_MCP_SAVED_SEARCH_REPORT")
    if destination:
        path = Path(destination)
        path.parent.mkdir(parents=True, exist_ok=True)
    # Reserve a new file before installation. Keep earlier attempts untouched.
    with path.open("x", encoding="utf-8") if destination else nullcontext() as stream:
        report = SearchReport()
        completed = False
        try:
            yield report
            assert tuple(report.lifecycle) == LIFECYCLE
            assert [r["case"] for r in report.runs] == ["by_name"] * RESTARTS + [
                "by_task",
                *CONTROLS,
            ]
            completed = True
        finally:
            if stream:
                json.dump(report.summary(completed), stream, allow_nan=False, indent=2)
                stream.write("\n")
