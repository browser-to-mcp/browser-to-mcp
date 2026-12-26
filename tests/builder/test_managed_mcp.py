"""End-to-end MCP requests without a dashboard, shell helpers or persistent previews."""

import asyncio
import os
import sys
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from builder_site import expected, proposal, serve, task
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


@asynccontextmanager
async def managed(store):
    env = {"TMPDIR": str(store.directory.parent)}
    if "PLAYWRIGHT_BROWSERS_PATH" in os.environ:
        env["PLAYWRIGHT_BROWSERS_PATH"] = os.environ["PLAYWRIGHT_BROWSERS_PATH"]
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-c",
            "from browser_to_mcp.cli import main; main()",
            "jobs",
            "--directory",
            str(store.directory),
            "server",
            "--managed",
        ],
        env=env,
    )
    async with stdio_client(params) as pipes, ClientSession(*pipes) as client:
        info = await client.initialize()
        assert "manages its own worker" in info.instructions
        yield client


async def call(client, name, **arguments):
    response = await client.call_tool(name, arguments)
    assert not response.isError, response
    return response.structuredContent


async def poll(client, job_id):
    async with asyncio.timeout(35):
        while True:
            job = await call(client, "read_build_job", job_id=job_id)
            if job["state"] not in {"running", "queued"}:
                return job
            await asyncio.sleep(0.1)


def request(base):
    return dict(
        request_key=str(uuid4()),
        task=task(base, max_pages=1),
        budgets={"browser_actions": 6},
        temporary=True,
    )


@pytest.mark.parametrize("mode", ["static_listing", "blank_price"])
def test_managed_preview_checks_rows_and_cleans_up(store, catalog_site, tmp_path, mode):
    site, base = catalog_site
    site.mode = mode
    payload = request(base)

    async def check():
        async with managed(store) as client:
            initial = await call(client, "start_task_build_job", **payload)
            job_id = initial["id"]
            again = await call(client, "start_task_build_job", **payload)
            assert again["id"] == job_id
            waiting = await poll(client, job_id)
            assert waiting["state"] == "waiting_for_input", waiting
            ctx = await call(client, "read_task_context", job_id=job_id)
            await call(
                client,
                "submit_task_proposal",
                job_id=job_id,
                question_id=ctx["question_id"],
                revision=ctx["revision"],
                proposal=proposal(paged=False),
            )
            result = await poll(client, job_id)
            assert result["temporary"] and result["artifact"] is None
            if mode == "static_listing":
                assert result["state"] == "completed", result
                assert result["preview"]["result"] == expected(base, (0, 1))
                assert result["usage"]["browser_actions"] == 6
                assert result["usage"]["model_requests"] == 0
            else:
                assert result["state"] == "failed", result
                assert "preview" not in result
            async with asyncio.timeout(6):
                while list(tmp_path.glob("browser-to-mcp-preview-*")):
                    await asyncio.sleep(0.05)
            assert await call(client, "start_task_build_job", **payload) == result
            assert not store.directory.exists()
        assert len(site.hits) == 2

    with serve() as (outside, outside_base):
        site.outside_url = outside_base.replace("127.0.0.1", "localhost")
        asyncio.run(check())
        assert not outside.hits


def test_managed_preview_disconnect_and_cancel(store, catalog_site, tmp_path):
    _, base = catalog_site

    async def check():
        async with managed(store) as client:
            for cancel in [True, False]:
                initial = await call(client, "start_task_build_job", **request(base))
                job_id = initial["id"]
                if cancel:
                    await call(client, "cancel_build_job", job_id=job_id)
                    assert (await poll(client, job_id))["state"] == "cancelled"
                else:
                    assert (await poll(client, job_id))["state"] == "waiting_for_input"
                    assert list(tmp_path.glob("browser-to-mcp-preview-*"))
        assert not list(tmp_path.glob("browser-to-mcp-preview-*"))
        assert not store.directory.exists()

    asyncio.run(check())


def test_temporary_server_identifies_launch_failure_before_navigation(
    store, catalog_site, tmp_path, monkeypatch
):
    site, base = catalog_site
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "empty-cache"))

    async def check():
        async with managed(store) as client:
            initial = await call(client, "start_task_build_job", **request(base))
            result = await poll(client, initial["id"])
            assert result["state"] == "failed"
            assert result["stage"] == "launch_browser"
            assert result["error"]["code"] == "chromium_missing"
            assert result["usage"]["browser_actions"] == 1
            assert "preview" not in result and "empty-cache" not in str(result)

    asyncio.run(check())
    assert not site.hits and not store.directory.exists()


def test_managed_listing_frames_report_inspection_and_preview(store, catalog_site):
    site, base = catalog_site
    rows = (
        '<main id="catalog"><article><a class="title" title="Book" href="/products/book">'
        'Book</a><b class="price">£2</b></article></main>'
    )
    site.markup = rows + '<aside><iframe src="/widget?token=PRIVATE"></iframe></aside>'

    async def check():
        async with managed(store) as client:
            payload = request(base) | {"temporary": False}
            job_id = (await call(client, "start_task_build_job", **payload))["id"]
            waiting = await poll(client, job_id)
            assert waiting["state"] == "waiting_for_input", waiting
            assert waiting["frames"] == [
                dict(
                    stage="inspection",
                    relationship="peripheral",
                    host="127.0.0.1",
                    action="skipped",
                )
            ]
            ctx = await call(client, "read_task_context", job_id=job_id)
            assert "PRIVATE" not in str(ctx)
            site.markup = rows.replace("<article>", '<iframe src="/PRIVATE"></iframe><article>')
            await call(
                client,
                "submit_task_proposal",
                job_id=job_id,
                question_id=ctx["question_id"],
                revision=ctx["revision"],
                proposal=proposal(paged=False),
            )
            failed = await poll(client, job_id)
            assert failed["error"]["code"] == "page_frame"
            assert failed["frames"][-1] == dict(
                stage="preview", relationship="listing", host="127.0.0.1", action="blocked"
            )
            assert "PRIVATE" not in str(failed)
            assert not failed.get("artifact") and not failed.get("preview")

    asyncio.run(check())
    assert site.hits == ["/books/?q=notebook"] * 2
