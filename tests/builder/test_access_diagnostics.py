"""One loopback listing through inspection, preview, disposable reads and MCP."""

import asyncio
import json

import pytest
from test_listing_inspection import finish, listing, start
from test_managed_mcp import call, managed, poll
from test_retrieval import request

from browser_to_mcp.jobs.candidate import check_candidate
from browser_to_mcp.replay import WorkflowExecutionError, replay_workflow
from browser_to_mcp.server import create_server

VERIFY = """
<title>Security check</title><h1>Verify you are human</h1>
<p>PRIVATE</p><script>fetch('/never?value=PRIVATE',{method:'POST',body:'PRIVATE'})</script>
"""


@pytest.mark.parametrize(
    ("mode", "reason", "code", "status"),
    [
        ("denied_with_frame", "access_denied", "page_http_error", 403),
        ("unauthorized", "sign_in_required", "page_http_error", 401),
        ("limited", "rate_limited", "page_http_error", 429),
        ("redirect", "redirect", "page_redirect", 302),
        ("verify", "verification_required", "page_write_request", 200),
        ("password", "sign_in_required", "task_login", 200),
    ],
)
def test_access_failure_stops_build(store, catalog_site, mode, reason, code, status):
    site, base = catalog_site
    site.mode = mode
    if mode == "verify":
        site.markup = VERIFY
    elif mode == "password":
        site.markup = '<h1>Sign in</h1><input type="password" value="PRIVATE">'
    job = start(store, base)
    assert job["state"] == "failed" and not job.get("artifact")
    assert job["error"]["code"] == code
    message = job["error"]["message"]
    assert f"[{reason}, inspection, 127.0.0.1, HTTP response {status}" in message
    assert "unverified" in message and "PRIVATE" not in json.dumps(job)
    assert job["usage"]["model_requests"] == 0
    assert "recovery" not in job
    assert site.hits == ["/books/?q=notebook"]


def test_verification_stops_preview_and_mcp_replay_with_unknown_coverage(
    store, catalog_site, tmp_path
):
    site, base = catalog_site
    site.markup = '<h1>Verification jobs</h1><script src="/optional.js"></script>' + listing(2)
    ready = finish(store, start(store, base))
    assert ready["state"] == "ready_for_review"
    loaded, _ = check_candidate(store.read_artifact(ready["id"], "draft").decode())
    server = create_server([loaded], trace_dir=tmp_path / "traces")
    for _ in range(2):
        response = asyncio.run(server.call_tool("collect_products", {"query": "notebook"}))
        assert not response.isError, response
        assert [row["title"] for row in response.structuredContent["outputs"]["result"]] == [
            "Shirt 0",
            "Shirt 1",
        ]
        assert response.meta["verification"]["result"]["returned"] == 2
    assert ready["usage"]["model_requests"] == 0
    waiting = start(store, base)
    site.markup = VERIFY + listing(2)
    checked = finish(store, waiting)
    assert "verification_required, preview" in checked["error"]["message"]
    with pytest.raises(WorkflowExecutionError) as error:
        asyncio.run(replay_workflow(loaded, ["query=notebook"], draft_preview=True))
    assert "verification_required, preview" in error.value.message
    denied = asyncio.run(server.call_tool("collect_products", {"query": "notebook"}))
    assert denied.isError
    message = denied.structuredContent["message"]
    assert "verification_required, execution" in message and "policy=write_request" in message
    report = denied.meta["verification"]["result"]
    assert report["evidence"] == "unknown" and report["request_satisfied"] is None
    assert report["stop_reason"] == "blocked" and report["returned"] == 0
    assert "PRIVATE" not in str(denied)
    for trace in (tmp_path / "traces").glob("*.json"):
        assert "PRIVATE" not in trace.read_text()
    assert not list((tmp_path / "traces").glob("*.png"))
    assert not any(isinstance(hit, tuple) for hit in site.hits)


def test_disposable_mcp_reports_challenge_without_retaining_draft(store, catalog_site, tmp_path):
    site, base = catalog_site
    site.markup = VERIFY

    async def exercise():
        async with managed(store) as client:
            initial = await call(client, "start_task_build_job", **request(base))
            failed = await poll(client, initial["id"])
            assert failed["error"]["code"] == "page_write_request"
            assert "verification_required" in failed["error"]["message"]
            assert failed["execution"]["verified_count"] == 0
            assert "PRIVATE" not in json.dumps(failed)

    asyncio.run(exercise())
    assert site.hits == ["/roles"]
    assert not store.directory.exists() and not list(tmp_path.glob("browser-to-mcp-preview-*"))


@pytest.mark.parametrize(
    "markup,expected",
    [
        (
            "<h1>Please verify you are human</h1>"
            "<script>fetch('/challenge?ref=PRIVATE',{method:'POST'})</script>",
            "verification_required",
        ),
        (
            "<h1>Security check</h1><input name='captcha' value='PRIVATE'>",
            "verification_required",
        ),
        (
            "<h1>Job listings</h1>"
            "<script>fetch('/challenge?ref=PRIVATE',{method:'POST'})</script>",
            "insufficient_evidence",
        ),
        (
            "<h1>Verify you are human</h1>"
            "<script>fetch('/metrics?ref=PRIVATE',{method:'POST'})</script>",
            "insufficient_evidence",
        ),
    ],
)
def test_corroboration_and_receiver_traffic(store, catalog_site, markup, expected):
    site, base = catalog_site
    site.markup = markup
    job = start(store, base)
    assert job["state"] == "failed"
    assert expected in job["error"]["message"]
    assert "PRIVATE" not in json.dumps(job)
    assert site.hits == ["/books/?q=notebook"]


def test_broken_selector_is_not_reported_as_an_access_refusal(store, catalog_site):
    site, base = catalog_site
    site.markup = listing(3, damaged=1)
    result = finish(store, start(store, base))
    assert result["error"]["code"] == "preview_failed"
    assert "access" not in result["error"]["message"]
