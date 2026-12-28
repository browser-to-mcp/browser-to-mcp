"""Meter trusted worker operations and own every resource for one job phase."""

from __future__ import annotations

import asyncio
import json
from contextlib import AsyncExitStack
from time import monotonic
from urllib.parse import urljoin

from playwright.async_api import async_playwright

from browser_to_mcp import listing_reads
from browser_to_mcp.authoring.records import check_record_preview
from browser_to_mcp.browser.manager import open_browser
from browser_to_mcp.browser.providers.local import LocalChromium
from browser_to_mcp.browser_policy import BrowserBoundary
from browser_to_mcp.chromium import ChromiumLaunchError
from browser_to_mcp.chromium_install import ChromiumInstallError
from browser_to_mcp.observation.dom import MAX_BYTES, observe
from browser_to_mcp.observation.network import dependencies
from browser_to_mcp.observation.shadow_dom import snapshot_script
from browser_to_mcp.operations.details import detail_document, enrich, permitted
from browser_to_mcp.planner.initial import InitialList
from browser_to_mcp.planner.recovery import can_reobserve
from browser_to_mcp.records import cancellable_page_operation, extract_records
from browser_to_mcp.runtime.budgets import MAX_WEB_REQUESTS
from browser_to_mcp.structured_outputs import OutputValidationError, validate_record_output
from browser_to_mcp.verification.completeness import Verification, listing_report

from .candidate import ASSIGNMENT, check_candidate
from .models import JobError
from .retrieval import execute_listing, static_read


class JobContext:
    def __init__(self, store, job_id):
        self.store, self.job_id = store, job_id
        self.resources = AsyncExitStack()
        self._browser = None

    async def __aenter__(self):
        await self.resources.__aenter__()
        return self

    async def __aexit__(self, exc_type, error, traceback):
        if self._browser and isinstance(error, JobError):
            if error.code.startswith("page_") or error.code in {
                "task_login",
                "task_challenge",
                "listing_not_ready",
                "preview_failed",
                "execution_failed",
                "listing_source_changed",
                "listing_stalled",
                "listing_ambiguous",
                "listing_record_limit",
            }:
                error.diagnostic = self._browser.diagnostic()
        closed = await self.resources.__aexit__(exc_type, error, traceback)
        if self._browser and self._browser.requests_left is not None:
            self.store.note_requests(
                self.job_id,
                self._browser.requests_left,
                dependencies(self._browser.diagnostic().navigation),
            )
        return closed

    def begin_correction(self, task, error, digest):
        browser = self._browser
        if not browser or not browser.can_reobserve(task, error.reason):
            raise error
        if not self.store.begin_correction(
            self.job_id, error.reason, digest, browser.requests_left
        ):
            raise error
        return browser

    async def browser(self):
        if self._browser is not None:
            self.store.reserve(self.job_id, browser_actions=0)
            return self._browser
        # Startup consumes an action too; the immutable request owns the host list.
        self.store.reserve(self.job_id, browser_actions=1)
        job = self.store.internal(self.job_id)
        document = None
        observe_listing = False
        listing = False
        reads = None
        feed_only = False
        resources = ()
        frame_reads = ()
        if job["kind"] == "generate_workflow":
            task = self.store.read_task(job)
            feed_only = task.feed_only
            domains = task.allowed_domains
            observe_listing = task.shape == "array" and not task.inventory
            listing = observe_listing and task.max_pages == 1
            resources = tuple(task.resource_hosts)
            frame_reads = tuple(task.frame_reads)
            if static_read(job):
                document = task.start_url
        else:
            source = self.store.read_artifact(self.job_id, "input").decode("utf-8")
            loaded, _ = check_candidate(source)
            domains = loaded.workflow.permissions.allowed_domains
        requests_left = job.get("requests_left", MAX_WEB_REQUESTS) if observe_listing else None
        if requests_left == 0:
            raise JobError("page_request_limit")
        try:
            remaining = job["deadline"] - self.store.clock()
            session = await self.resources.enter_async_context(
                open_browser(
                    provider=LocalChromium(install_missing=True),
                    playwright_factory=async_playwright,
                    deadline=asyncio.get_running_loop().time() + remaining,
                )
            )
        except TimeoutError:
            raise JobError("budget_wall_seconds") from None
        except ChromiumInstallError:
            raise JobError("chromium_missing") from None
        except ChromiumLaunchError as error:
            raise JobError(error.code) from None
        if job["kind"] == "generate_workflow" and task.read_profile:
            batches = 1
            if job["phase"] == "check_proposal" and job.get("retrieval", {}).get("count"):
                batches = task.max_pages
            try:
                reads = listing_reads.start_session(
                    task.read_profile, task.start_url, session.playwright.request, batches
                )
            except ValueError:
                raise JobError("invalid_feed_task" if feed_only else "invalid_task") from None
            listing = True
        stage = "preview" if feed_only or job["phase"] == "check_proposal" else "inspection"
        boundary = BrowserBoundary(
            domains,
            document_only=document is not None,
            static_prefix=bool(
                document and job.get("temporary") and job.get("retrieval") and not task.details
            ),
            initial_list=InitialList.for_job(job, task) if observe_listing else None,
            listing=listing,
            frame_stage=stage if observe_listing else None,
            access_stage=stage,
            requests_left=requests_left,
            resource_hosts=resources,
            frame_reads=frame_reads,
            charge_frame=lambda: self.store.reserve(self.job_id, browser_actions=1),
            reads=reads,
            feed_only=feed_only,
        )
        if (
            boundary.frames
            and listing
            and job.get("temporary")
            and job.get("retrieval")
            and not reads
            and not task.paging_mode
        ):
            frames = boundary.frames
            frames.allow_prefix = not frames.static_prefix
            for notice in job.get("frames", []):
                if notice.get("coverage") == "pending":
                    frames.partial = True
                    if frames.reader:
                        frames.reader.refused = notice["trigger"]
        if document:
            boundary.expect_document(document)
            if listing and not reads and not frame_reads and not task.inputs:
                boundary.enable_static_listing(document)
        context = await session.context(boundary)
        page = await context.new_page()
        self._browser = JobBrowser(
            self, page, boundary, listing=observe_listing, static=document is not None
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
        self.verification: dict[str, Verification] = {}
        self._context, self._page, self._boundary = context, page, boundary

    def diagnostic(self):
        return self._boundary.diagnostic()

    @property
    def initial_list(self):
        initial = self._boundary.initial_list
        return initial.observed if initial else None

    @property
    def initial_selection(self):
        return self._boundary.initial_list.selection if self.initial_list else None

    @property
    def requests_left(self):
        return self._boundary.requests_left

    def can_reobserve(self, task, code):
        return (
            self._listing
            and not self._static
            and not task.read_profile
            and not task.frame_reads
            and self._page.url == task.start_url
            and can_reobserve(code, self.diagnostic())
        )

    async def _call(self, operation):
        self._context.store.reserve(self._context.job_id, browser_actions=1)
        self._check_boundary()
        try:
            result = await cancellable_page_operation(self._page, operation())
            await self._boundary.check_blocked_frames()
            await self._boundary.check_access()
        except Exception:
            # A refusal can surface as a navigation or parsing error. Prefer the recorded
            # policy failure, otherwise propagate the original exception unchanged.
            await self._boundary.check_access()
            self._check_boundary()
            raise
        finally:
            frames = self._boundary.frames
            if frames and frames.notices:
                self._context.store.note_frames(self._context.job_id, frames.notices)
            blocked = tuple(self._boundary.blocked_resources)
            if blocked != self._noted:
                self._context.store.note_resources(self._context.job_id, blocked)
                self._noted = blocked
        self._check_boundary()
        return result

    def _check_boundary(self):
        if self._boundary.failure:
            raise JobError("page_" + self._boundary.failure.code) from None
        if self._boundary.access_stop:
            raise JobError(
                "task_login" if self._boundary.access.login else "task_challenge"
            ) from None

    async def goto(self, url, *, pinned=False):
        if (
            pinned
            or self._boundary.reads
            or (self._boundary.frames and self._boundary.frames.reader)
        ):
            self._boundary.expect_document(url)

        async def navigate():
            if self._boundary.native_listing:
                return await self._boundary.native_listing.goto(self._page, url, 30000)
            response = await self._page.goto(url, wait_until="domcontentloaded", timeout=30000)
            if self.initial_list and not await self._boundary.initial_list.styles_ready(self._page):
                self._boundary.deny("listing_styles")
            return response

        response = await self._call(navigate)
        if response is None or not 200 <= response.status < 300:
            raise JobError("page_http_error")
        if self.initial_list:
            self._static = True

    async def text(self, selector):
        text = await self._call(lambda: self._page.locator(selector).inner_text(timeout=5000))
        self._context.store.reserve(self._context.job_id, output_bytes=len(text.encode()))
        return text

    async def inspect(self, *, inventory=False):
        value = await self._call(
            lambda: observe(
                self._page,
                self._boundary,
                self._check_boundary,
                inventory=inventory,
                listing=self._listing,
                static=self._static,
                frames=self._boundary.frames,
            )
        )
        return self._meter_observation(value)

    def _meter_observation(self, value):
        size = len(json.dumps(value, ensure_ascii=False).encode())
        if size > MAX_BYTES or value.get("clipped"):
            raise JobError("page_too_large")
        self._context.store.reserve(self._context.job_id, output_bytes=size)
        return value

    async def sample_detail(self, task, nodes):
        """Give the proposer one bounded sample without leaving the listing."""

        async def sample():
            base = await self._page.evaluate("document.baseURI")
            for node in nodes:
                href = node["attrs"].get("href")
                if node["tag"] != "a" or not href:
                    continue
                if node.get("unsafe_control") and not node.get("link_only"):
                    continue
                # Snapshot attributes stop at 512 characters. Never follow a prefix.
                if len(href) >= 512 or "?" in href or "#" in href:
                    continue
                url = urljoin(base, href)
                if permitted(task.start_url, url, task.details):
                    async with detail_document(self._page, self._boundary, url, "details") as doc:
                        return url, await doc.evaluate(snapshot_script(), False)
            raise JobError("task_missing_data")

        try:
            url, view = await self._call(sample)
        except OutputValidationError:
            raise JobError("detail_unavailable") from None
        return url, self._meter_observation(view)

    async def preview(self, workflow, *, sampled_groups=None):
        """Validate the proposed fields on this page using the normal fixed extractor."""
        self._boundary.access_stage = "preview"
        started = monotonic()
        if workflow.inventory:
            inspected = await self._preview_inventory(workflow)
            self.verification["result"] = Verification(
                stage="preview",
                scope="inventory",
                inspected=inspected,
                returned=1,
                stop_reason="preview",
                evidence="preview_only",
                request_satisfied=None,
                source_exhausted=None,
                duration_seconds=monotonic() - started,
                method="playwright",
            )
            return
        step = workflow.steps[-1]
        # In-place snapshots cap the initial rows at max_items. Only replay advances
        # the listing. Numbered previews still skip all navigation checks.
        if step.paging and not step.paging.mode:
            step = step.model_copy(update={"paging": None})
        definition = step.record.listing_output(workflow.outputs[step.id])

        frames = self._boundary.frames
        if frames:
            frames.stage = "preview"
        reads = self._boundary.reads
        if workflow.permissions.feed_only:
            async with asyncio.timeout(step.timeout_seconds):
                raw = await self._call(lambda: reads.read_titles(self._boundary))
        else:
            raw = await self._call(
                lambda: extract_records(
                    self._page,
                    step,
                    definition,
                    sampled_groups=sampled_groups,
                    frames=frames,
                    initial=self._boundary.initial_list,
                )
            )
        if reads and not reads.covers(
            raw, step.record.fields, prefix=bool(step.paging and len(raw) == definition.max_items)
        ):
            raise JobError("listing_incomplete")
        paging = workflow.steps[-1].paging
        matched = None
        if paging and paging.filters:
            typed = validate_record_output(raw, definition, None, f"outputs.{step.id}")
            sample = [
                source
                for source, row in zip(raw, typed, strict=True)
                if all(rule.matches(row) for rule in paging.filters)
            ]
            matched = len(sample)
            # A preview may have zero qualifying rows while later batches have matches.
            checked = (
                validate_record_output(sample, definition, step.record, f"outputs.{step.id}")
                if sample
                else []
            )
        else:
            checked = validate_record_output(raw, definition, step.record, f"outputs.{step.id}")
        if workflow.details and checked:
            job = self._context.store.internal(self._context.job_id)
            if not job.get("retrieval"):
                sample = await self._call(
                    lambda: enrich(
                        self._page, self._boundary, workflow, checked[:1], self._check_boundary
                    )
                )
                self._check_sample(sample)
        self._check_sample(checked)
        item = not isinstance(checked, list)
        size = 1 if item else len(checked)
        self.verification[step.id] = listing_report(
            step=workflow.steps[-1],
            inputs={},
            inspected=1 if item else len(raw),
            matched=matched,
            returned=size,
            reason="preview",
            seconds=monotonic() - started,
            unique=size if step.record.duplicates != "keep" else None,
            preview=True,
            item=item,
        )
        return checked

    async def retrieve(self, workflow, request, groups):
        self._boundary.access_stage = "execution"
        if frames := self._boundary.frames:
            frames.stage = "execution"

        async def run():
            return await execute_listing(
                self._page,
                workflow,
                count=request["count"],
                boundary=self._boundary,
                check_boundary=self._check_boundary,
                groups=groups,
                context=self._context,
            )

        execution = await self._call(run)
        self._check_sample(execution["result"])
        return execution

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
        return len(rows)
