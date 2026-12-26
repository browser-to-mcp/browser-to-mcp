"""Approve only a resource observed by the original job, via the local review screen."""

import asyncio
import json
from uuid import uuid4

import pytest
from builder_site import serve, task
from playwright.async_api import async_playwright, expect
from test_security import interface

from browser_to_mcp.interface.service import InterfaceError
from browser_to_mcp.jobs.models import Budgets
from browser_to_mcp.jobs.worker import execute_phase


def test_dashboard_decline_then_retry_with_one_reviewed_grant(tmp_path):
    async def exercise(service, server, base, outside):
        store = service.jobs
        job = store.start_task(str(uuid4()), task(base, max_pages=1), Budgets(browser_actions=6))
        store.claim()
        await execute_phase(store, job["id"])
        failed = store.read(job["id"])
        assert failed["error"]["code"] == "listing_not_ready"
        resource = next(r for r in failed["blocked_resources"] if r["resource_type"] == "script")
        assert len(resource["script_url_sha256"]) == 64
        args = dict(
            job_id=job["id"],
            revision=failed["revision"],
            resource=resource,
            request_key=str(uuid4()),
        )
        with pytest.raises(InterfaceError):
            service.dispatch("retry-resource", args)
        with pytest.raises(InterfaceError):
            service.dispatch(
                "retry-resource",
                dict(args, resource=resource | {"host": "other.invalid"}, approve=True),
            )

        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page()
            await page.goto(server.url)
            await page.get_by_role("button", name="Build jobs", exact=True).click()
            review = page.get_by_role("button", name="Review script from localhost")
            await expect(review).to_be_visible()
            await expect(page.locator("#job-list")).not_to_contain_text("PRIVATE")
            for approve in (False, True):
                async with page.expect_event("dialog", timeout=5000) as event:
                    await review.click()
                dialog = await event.value
                assert "localhost" in dialog.message and "127.0.0.1" in dialog.message
                if not approve:
                    await dialog.dismiss()
                    assert len(service.status()["jobs"]) == 1 and not outside.hits
                else:
                    await dialog.accept()
            await expect(page.locator("#job-list article")).to_have_count(2)
            await browser.close()
        retry = store.claim()
        source = json.loads(store.read_artifact(retry["id"], "input"))
        assert source["resource_hosts"] == [{k: v for k, v in resource.items() if k != "method"}]
        assert source["allowed_domains"] == ["127.0.0.1"]
        await execute_phase(store, retry["id"])
        result = store.read(retry["id"])
        assert result["state"] == "waiting_for_input", result
        assert result["blocked_resources"] == [
            {"host": "localhost", "method": "GET", "resource_type": "stylesheet"}
        ]
        assert outside.hits == ["/load.js?name=PRIVATE"]
        assert store.read(job["id"]) == failed

    with (
        interface(tmp_path) as (service, server),
        serve() as (site, base),
        serve() as (outside, origin),
    ):
        cdn = origin.replace("127.0.0.1", "localhost")
        site.markup = (
            f'<link rel="stylesheet" href="{cdn}/asset.css">'
            '<main id="catalog" role="list"></main>'
            f'<script src="{cdn}/load.js?name=PRIVATE"></script>'
        )
        outside.script = 'document.querySelector("main").innerHTML = "<article>Role</article>"'
        asyncio.run(exercise(service, server, base, outside))
