"""Only match a completed, verified first page. Never echo untrusted job data."""

import json
import runpy
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts" / "pilot_listing.py"
PILOT = runpy.run_path(str(SCRIPT))


def test_independent_first_pages_are_distinct():
    for site, count in [("books", 11), ("laptops", 15), ("clothing", 10)]:
        rows = PILOT["answers"](site)
        assert len(rows) == len({row["product_url"] for row in rows}) == count
        assert all(set(row) == {"title", "price_text", "product_url"} for row in rows)


@pytest.fixture
def job(monkeypatch):
    rows = [
        {"title": "private-book", "price_text": "$1", "product_url": path}
        for path in ("one", "two")
    ]
    monkeypatch.setitem(PILOT["compare"].__globals__, "answers", lambda site: rows)
    proof = dict(
        stage="execution",
        scope="first_page",
        evidence="validated_rows",
        stop_reason="first_page",
        inspected=2,
        valid_matches=2,
        unique_records=2,
        returned=2,
        conflicts=0,
        request_satisfied=True,
        source_exhausted=None,
        method="playwright",
        duration_seconds=0.05,
    )
    preview = proof | dict(
        stage="preview", evidence="preview_only", stop_reason="preview", request_satisfied=None
    )
    return dict(
        id="private-job",
        state="completed",
        kind="generate_workflow",
        stage="execute_listing",
        temporary=True,
        generation="client",
        cancel_requested=False,
        error=None,
        usage={"model_requests": 0, "cost_microusd": 0},
        retrieval={"static_only": True},
        elapsed_seconds=3.5,
        report=dict(
            provider="mcp_client",
            cost_basis="external_client",
            prompt_tokens=None,
            completion_tokens=None,
            model_seconds=None,
            browser_seconds=1.0,
            api_cost_microusd=None,
            checks=["schema", "policy", "compiler", "first_page_preview"],
            verification={"result": preview},
        ),
        preview={"partial": True, "returned": 2},
        execution=dict(
            status="completed",
            batches_read=1,
            verified_count=2,
            result=[dict(row) for row in rows],
            stop_reason="first_page",
            verification=proof,
        ),
    )


def test_only_report_first_page_and_keep_client_cost_unknown(job, tmp_path, monkeypatch, capsys):
    path = tmp_path / "read.json"
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "books", str(path)])
    path.write_text(json.dumps(job))
    assert PILOT["main"]() == 0
    output = capsys.readouterr().out
    assert "private-" not in output
    summary = json.loads(output)
    assert summary["matched"] and summary["scope"] == "first_page"
    assert summary["source_exhausted"] is None
    assert summary["client_cost_microusd"] is None and summary["worker_model_requests"] == 0
    job["execution"]["result"].reverse()
    path.write_text(json.dumps(job))
    assert PILOT["main"]() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "rows_or_order_changed"
    path.write_text('{"id":"private-job","id":"duplicate"}')
    with pytest.raises(SystemExit, match="2"):
        PILOT["main"]()
    assert "private-" not in capsys.readouterr().err


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("state", "failed"),
        ("state", "cancelled"),
        ("execution", None),
        ("generation", "provider"),
        ("usage", {}),
        ("usage", {"model_requests": 1}),
        ("preview", {"partial": False, "returned": 2}),
        ("report.checks", ["schema"]),
        ("execution.status", "partial"),
        ("execution.verified_count", 1),
        ("execution.verification.conflicts", 1),
        ("execution.verification.stage", "preview"),
        ("execution.verification.request_satisfied", False),
        ("execution.batches_read", 2),
    ],
)
def test_refuse_missing_or_inconsistent_evidence(job, key, value):
    *path, field = key.split(".")
    current = job
    for part in path:
        current = current[part]
    current[field] = value
    result = PILOT["compare"]("books", job)
    assert result["matched"] is False and result["reason"]
    assert "private-" not in json.dumps(result)


def test_ten_page_draft_only_proves_a_single_clothing_page(job):
    job["retrieval"]["static_only"] = False
    job["report"]["verification"]["result"].update(scope="pages", page_limit=10)
    proof = job["execution"]["verification"]
    proof.update(page_limit=1, source_exhausted=False)
    summary = PILOT["compare"]("clothing", job)
    assert summary["matched"] and summary["source_exhausted"] is False
    proof["source_exhausted"] = True
    assert not PILOT["compare"]("clothing", job)["matched"]


def test_same_count_with_changed_price_or_duplicate_link_fails(job):
    row = job["execution"]["result"][1]
    row["price_text"] = "$2"
    assert not PILOT["compare"]("books", job)["matched"]
    row.update(price_text="$1", product_url="one")
    assert not PILOT["compare"]("books", job)["matched"]
