"""Meter trusted worker operations and own every resource for one job phase."""

from __future__ import annotations

import asyncio
import json
from contextlib import AsyncExitStack
from importlib.resources import files

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from browser_to_mcp import listing_reads
from browser_to_mcp.authoring.records import check_record_preview
from browser_to_mcp.browser_policy import BrowserBoundary
from browser_to_mcp.chromium import ChromiumLaunchError, launch_chromium
from browser_to_mcp.chromium_install import ChromiumInstallError
from browser_to_mcp.records import cancellable_page_operation, extract_records
from browser_to_mcp.structured_outputs import validate_record_output

from .candidate import ASSIGNMENT, check_candidate
from .models import JobError


class JobContext:
    def __init__(self, store, job_id):
        self.store, self.job_id = store, job_id
        self.resources = AsyncExitStack()
        self._browser = None

    async def __aenter__(self):
        await self.resources.__aenter__()
        return self

    async def __aexit__(self, *args):
        return await self.resources.__aexit__(*args)

    async def browser(self):
        if self._browser is not None:
            self.store.reserve(self.job_id, browser_actions=0)
            return self._browser
        # Startup consumes an action too; the immutable request owns the host list.
        self.store.reserve(self.job_id, browser_actions=1)
        source = self.store.read_artifact(self.job_id, "input").decode("utf-8")
        job = self.store.internal(self.job_id)
        document = None
        listing = False
        reads = None
        resources = ()
        if job["kind"] == "generate_workflow":
            from browser_to_mcp.builder.contracts import check_task

            task, _ = check_task(json.loads(source))
            domains = task.allowed_domains
            listing = task.shape == "array" and task.max_pages == 1 and not task.inventory
            resources = tuple(task.resource_hosts)
            if job.get("temporary"):
                document = task.start_url
        else:
            loaded, _ = check_candidate(source)
            domains = loaded.workflow.permissions.allowed_domains
        playwright = await self.resources.enter_async_context(async_playwright())
        try:
            browser = await launch_chromium(playwright, headless=True, install_missing=True)
        except ChromiumInstallError:
            raise JobError("chromium_missing") from None
        except ChromiumLaunchError as error:
            raise JobError(error.code) from None
        self.resources.push_async_callback(browser.close)
        if job["kind"] == "generate_workflow" and task.read_profile:
            reads = listing_reads.start_session(
                task.read_profile, task.start_url, playwright.request, 1
            )
            listing = True
        boundary = BrowserBoundary(
            domains,
            document_only=document is not None,
            listing=listing,
            resource_hosts=resources,
            reads=reads,
        )
        if document:
            boundary.expect_document(document)
        context = await boundary.create_context(browser)

        async def close():
            boundary.closing = True
            await context.close()

        self.resources.push_async_callback(close)
        page = await context.new_page()
        self._browser = JobBrowser(
            self, page, boundary, listing=listing, static=document is not None
        )
        return self._browser

    async def model_request(self, request, *, token_limit: int, cost_microusd: int):
        """Reserve the provider's upper bounds before dispatch; never refund a reservation.

        A future provider must enforce token_limit and supply a conservative cost bound.
        Credentials stay in the provider, never in job records or arguments to this service.
        """
        if type(token_limit) is not int or token_limit <= 0:
            raise JobError("invalid_request")
        self.store.reserve(
            self.job_id, model_requests=1, tokens=token_limit, cost_microusd=cost_microusd
        )
        result = await request(token_limit=token_limit)
        if not isinstance(result, str):
            raise JobError("worker_failed")
        self.store.reserve(self.job_id, output_bytes=len(result.encode()))
        return result

    async def process(self, *command):
        """Own an internal helper, never a command taken from a job request."""
        self.store.reserve(self.job_id, browser_actions=0)  # state/deadline/cancellation check
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )

        async def close():
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 3)
                except TimeoutError:
                    process.kill()
                    await process.wait()

        self.resources.push_async_callback(close)
        return process


class JobBrowser:
    """Small metered browser interface for trusted builders; no page-supplied code."""

    def __init__(self, context, page, boundary, *, listing=False, static=False):
        self._listing, self._static = listing, static
        self._noted = ()
        self._context, self._page, self._boundary = context, page, boundary

    async def _call(self, operation):
        self._context.store.reserve(self._context.job_id, browser_actions=1)
        self._check_boundary()
        try:
            result = await cancellable_page_operation(self._page, operation())
            await self._boundary.check_blocked_frames()
        except (PlaywrightError, JobError):
            self._check_boundary()
            raise
        finally:
            blocked = tuple(self._boundary.blocked_resources)
            if blocked != self._noted:
                self._context.store.note_resources(self._context.job_id, blocked)
                self._noted = blocked
        self._check_boundary()
        return result

    def _check_boundary(self):
        if self._boundary.failure:
            raise JobError("page_" + self._boundary.failure.code) from None

    async def goto(self, url, *, pinned=False):
        if pinned or self._boundary.reads:
            self._boundary.expect_document(url)
        response = await self._call(
            lambda: self._page.goto(url, wait_until="domcontentloaded", timeout=30000)
        )
        if response is None or not 200 <= response.status < 300:
            raise JobError("page_http_error")

    async def text(self, selector):
        text = await self._call(lambda: self._page.locator(selector).inner_text(timeout=5000))
        self._context.store.reserve(self._context.job_id, output_bytes=len(text.encode()))
        return text

    async def _wait_for_listing(self):
        script = files("browser_to_mcp.builder").joinpath("listing_state.js").read_text("utf-8")
        reads = self._boundary.reads
        # A reviewed data request has its own 10 second network deadline.
        attempts = 55 if reads else 15
        for attempt in range(attempts + 1):
            state = await self._page.evaluate(script)
            self._check_boundary()
            if state == "ready" and (not reads or (reads.pages and not reads.pending)):
                return
            if self._static or attempt == attempts:
                raise JobError("task_missing_data" if self._static else "listing_not_ready")
            await self._page.wait_for_timeout(200)

    async def inspect(self, *, inventory=False):
        """Take a bounded DOM view using fixed application code, never model-generated JS."""

        async def snapshot():
            # Give initial scripts time to render before checking specific loading signals.
            await self._page.wait_for_timeout(500)
            if self._listing:
                await self._wait_for_listing()
            script = files("browser_to_mcp.builder").joinpath("snapshot.js").read_text("utf-8")
            return await self._page.evaluate(script, inventory)

        value = await self._call(snapshot)
        data = json.dumps(value, ensure_ascii=False)
        if value.get("clipped") or len(data.encode()) > 65536:
            raise JobError("page_too_large")
        self._context.store.reserve(self._context.job_id, output_bytes=len(data.encode()))
        return value

    async def preview(self, workflow, *, sampled_groups=None):
        """Validate the proposed fields on this page using the normal fixed extractor."""
        if workflow.inventory:
            await self._preview_inventory(workflow)
            return
        step = workflow.steps[-1]
        # In-place snapshots cap the initial rows at max_items. Only replay advances
        # the listing. Numbered previews still skip all navigation checks.
        if step.paging and not step.paging.mode:
            step = step.model_copy(update={"paging": None})
        definition = workflow.outputs[step.id]

        raw = await self._call(
            lambda: extract_records(self._page, step, definition, sampled_groups=sampled_groups)
        )
        reads = self._boundary.reads
        if reads and not reads.covers(
            raw, prefix=bool(step.paging and len(raw) == definition.max_items)
        ):
            raise JobError("listing_incomplete")
        checked = validate_record_output(raw, definition, step.record, f"outputs.{step.id}")
        self._check_sample(checked)
        return checked

    def _check_sample(self, checked):
        check_record_preview(checked)
        if ASSIGNMENT.search(json.dumps(checked)):
            raise JobError("preview_failed")
        self._context.store.reserve(
            self._context.job_id, output_bytes=len(json.dumps(checked).encode())
        )

    async def _preview_inventory(self, workflow):
        from browser_to_mcp.inventory.readers import (
            listing_reader,
            read_categories,
            read_detail,
            read_listing,
        )
        from browser_to_mcp.paging import check_page_url

        plan = workflow.inventory
        categories = await self._call(
            lambda: read_categories(self._page, workflow, plan.scope.categories)
        )
        self._check_sample(categories)
        first = categories[0]
        await self.goto(first["url"], pinned=True)
        reader = listing_reader(plan, first["url"])
        rows, nav = await self._call(
            lambda: read_listing(self._page, reader, plan, workflow.steps[0].url)
        )
        self._check_sample(rows)
        if not nav["end"]:
            check_page_url(
                first["url"], nav["url"], 2, reader, workflow.permissions.allowed_domains
            )
        if not rows:
            raise JobError("preview_failed")
        await self.goto(rows[0]["url"], pinned=True)
        product = await self._call(
            lambda: read_detail(self._page, plan, rows[0], "outputs.result.0")
        )
        if product["category"] != first["name"]:
            raise JobError("preview_failed")
        self._check_sample(product)
