"""Build, keep and replay a reviewed title draft without visible job cards."""

import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from test_automatic_reads import board as board
from test_automatic_reads import phase

from browser_to_mcp import listing_reads
from browser_to_mcp.jobs.mcp import create_job_server
from browser_to_mcp.jobs.models import Budgets, Retrieval
from browser_to_mcp.jobs.store import JobStore
from browser_to_mcp.library.store import Library
from browser_to_mcp.loader import load_workflow
from browser_to_mcp.replay import replay_workflow


@pytest.fixture
def title_board(board, monkeypatch):
    site = board("get")
    site.rule = replace(site.rule, scripts=(), title_selector="a.title")
    monkeypatch.setattr(listing_reads, "PROFILES", (site.rule,))
    site.html = """<main></main><script>location='/apply'</script><img src="/pixel">"""
    site.response = {
        "data": {"roles": [{"name": "  Designer "}, {"name": "Writer"}, {"name": "Designer"}]},
        "total": 3,
    }
    return site


def title_task(site):
    return {
        "name": "read_titles",
        "description": "Get distinct job titles in feed order.",
        "start_url": site.rule.page,
        "allowed_domains": ["127.0.0.1"],
        "inputs": {},
        "shape": "array",
        "fields": {"title": {"description": "Listing title"}},
        "feed_only": True,
    }


def start(store, site, *, retrieval=None):
    return store.start_task(
        str(uuid4()),
        title_task(site),
        Budgets(browser_actions=4 if retrieval else 3),
        retrieval=retrieval,
    )


def test_build_keep_and_replay_title_draft(store, title_board, tmp_path):
    site = title_board
    job = start(store, site)
    assert job["read_profile"] == site.rule.summary()
    ready = phase(store, job["id"])
    assert ready["state"] == "ready_for_review", ready.get("error")
    assert ready["question"]["kind"] == "review_draft"
    assert ready["usage"]["model_requests"] == 0
    assert ready["report"]["provider"] == "engine"
    assert "reviewed_response" in ready["report"]["checks"]
    preview = ready["report"]["verification"]["result"]
    assert preview["stage"] == "preview"
    assert (preview["inspected"], preview["returned"]) == (3, 2)
    traffic = [("GET", "/board", b"", None), ("GET", "/api?limit=25", b"", None)]
    assert site.calls == traffic

    store.answer(job["id"], ready["question"]["id"], ready["revision"], "keep")
    assert phase(store, job["id"])["state"] == "completed"
    draft = tmp_path / "titles.yaml"
    draft.write_bytes(store.read_artifact(job["id"], "draft"))
    loaded = load_workflow(draft)
    assert loaded.manifest_digest == ready["artifact"]["manifest_digest"]
    assert loaded.workflow.permissions.feed_only
    assert loaded.workflow.permissions.read_profile == site.rule.key
    record = loaded.workflow.steps[-1].record
    assert record.fields["title"].selector == site.rule.title_selector
    assert record.unique_by == "title" and record.duplicates == "deduplicate"
    library = Library(tmp_path / "library")
    review = library.import_draft(draft, origin="controlled listing")
    assert review["approval"] is None and not library.published()
    assert site.calls == traffic

    result = asyncio.run(replay_workflow(loaded, []))
    assert site.calls == traffic * 2
    assert result.outputs == {"result": [{"title": "Designer"}, {"title": "Writer"}]}
    assert result.verification["result"].evidence == "feed_order"


def test_mcp_feed_request_is_idempotent_and_never_asks_for_a_proposal(store, title_board):
    async def submit():
        server = create_job_server(store.directory)
        async with create_connected_server_and_client_session(server) as client:
            args = dict(
                request_key=str(uuid4()),
                task=title_task(title_board),
                budgets={"browser_actions": 3},
            )
            first = await client.call_tool("start_task_build_job", args)
            assert not first.isError
            repeated = await client.call_tool("start_task_build_job", args)
            assert repeated.structuredContent == first.structuredContent
            return first.structuredContent["id"]

    job_id = asyncio.run(submit())
    assert title_board.calls == []
    ready = phase(store, job_id)
    assert ready["question"]["kind"] == "review_draft"
    assert not store.artifact_path(job_id, "context").exists()
    assert not store.artifact_path(job_id, "proposal").exists()
    assert len(title_board.calls) == 2


@pytest.mark.parametrize("target", ["/board", "/api?limit=25"])
def test_title_draft_stops_at_first_403(store, title_board, target):
    site = title_board
    site.fail_path, site.failures = target, [403]
    job = phase(store, start(store, site)["id"])
    assert job["state"] == "failed" and job["artifact"] is None
    denied = "page" if target == "/board" else "feed"
    assert f"{denied} attempts=1, retries=0" in job["error"]["message"]
    assert job["usage"]["model_requests"] == 0
    expected = ["/board"] if target == "/board" else ["/board", target]
    assert [path for _, path, *_ in site.calls] == expected


def test_queued_title_draft_cannot_pick_up_a_changed_profile(store, title_board, monkeypatch):
    job = start(store, title_board)
    changed = replace(title_board.rule, title_selector=".another-title")
    monkeypatch.setattr(listing_reads, "PROFILES", (changed,))
    failed = phase(store, job["id"])
    assert failed["error"]["code"] == "invalid_feed_task"
    assert failed["artifact"] is None and not title_board.calls


def test_revoked_profile_cannot_be_kept_after_review(store, title_board, monkeypatch):
    ready = phase(store, start(store, title_board)["id"])
    monkeypatch.setattr(listing_reads, "PROFILES", ())
    store.answer(ready["id"], ready["question"]["id"], ready["revision"], "keep")
    failed = phase(store, ready["id"])
    assert failed["error"]["code"] == "invalid_candidate"
    assert failed["artifact"] is None
    assert len(title_board.calls) == 2


@pytest.mark.parametrize("temporary,count", [(True, None), (False, 1), (True, 10)])
def test_retrieval_checks_one_batch_without_reading_the_feed_twice(
    tmp_path, title_board, temporary, count
):
    store = JobStore(tmp_path / "reads", temporary=temporary)
    queued = start(store, title_board, retrieval=Retrieval(count=count))
    job = phase(store, queued["id"])
    assert job["state"] == ("completed" if temporary else "ready_for_review"), job.get("error")
    assert bool(job["artifact"]) is not temporary
    assert job["preview"] == {"partial": True, "returned": 2}
    result = job["execution"]
    assert result["status"] == "partial" and result["stop_reason"] == "feed_only"
    assert result["verification"]["evidence"] == "feed_order"
    assert result["verification"]["inspected"] == 3
    assert result["result"] == [{"title": "Designer"}, {"title": "Writer"}][:count]
    assert [path for _, path, *_ in title_board.calls] == ["/board", "/api?limit=25"]


def test_revocation_after_preview_stops_execution(store, title_board, monkeypatch):
    begin = store.begin_execution

    def revoke(job_id, preview):
        begin(job_id, preview)
        monkeypatch.setattr(listing_reads, "PROFILES", ())

    monkeypatch.setattr(store, "begin_execution", revoke)
    queued = start(store, title_board, retrieval=Retrieval())
    job = phase(store, queued["id"])
    assert job["state"] == "failed" and job["artifact"] is None
    assert job["error"]["code"] == "page_listing_response"
    assert "result" not in job["execution"]
    assert [path for _, path, *_ in title_board.calls] == ["/board", "/api?limit=25"]
