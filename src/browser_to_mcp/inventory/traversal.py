"""Sequential catalog reads under one deadline and one set of shared limits."""

import asyncio
import json
from contextlib import contextmanager
from time import monotonic
from urllib.parse import urlsplit

from browser_to_mcp.inventory.readers import listing_reader, read_detail, read_listing
from browser_to_mcp.inventory.values import Inventory
from browser_to_mcp.paging import check_page_url
from browser_to_mcp.records import cancellable_page_operation
from browser_to_mcp.structured_outputs import OutputValidationError, RecordConflict
from browser_to_mcp.tracing import TracePage


def _raw(value):
    """Feed computed numbers back through the same closed output validator as DOM cells."""
    if isinstance(value, list):
        return [_raw(row) for row in value]
    if isinstance(value, dict):
        return {k: _raw(v) for k, v in value.items()}
    return value if value is None or isinstance(value, str) else json.dumps(value)


class Traversal:
    def __init__(self, page, workflow, boundary, check, evidence, categories):
        self.page = page
        self.start, _, self.step = workflow.steps
        self.domains = workflow.permissions.allowed_domains
        self.plan = self.step.for_each
        self.boundary = boundary
        self.check = check
        self.evidence = evidence
        # Group order must follow the same reviewed source rows as the detail results.
        self.categories = categories
        self.inventory = Inventory(row["name"] for row in categories)
        self.visited = {self.start.url}
        self.cache = {}
        self.pages = self.rows = 0
        self.last_visit = monotonic()
        self.local = urlsplit(self.start.url).hostname in {"localhost", "127.0.0.1", "::1"}

    @contextmanager
    def observe(self, parent, number, index=None):
        start = monotonic()
        event = TracePage(
            parent_index=parent,
            page_number=number,
            row_index=index,
            rows_read=0,
            records_collected=0,
            outcome="failed",
            duration_seconds=0,
        )
        try:
            yield event
        except asyncio.CancelledError:
            event.outcome = "cancelled"
            raise
        finally:
            event.records_collected = len(self.inventory.products)
            event.duration_seconds = monotonic() - start
            self.evidence.append(event)

    async def visit(self, url):
        self.check()
        if url in self.visited:
            raise OutputValidationError("steps.result", "Repeated or cyclic navigation.")
        if 2 * (len(self.visited) + 1) > self.plan.scope.max_actions:
            raise OutputValidationError("steps.result", "Shared browser action limit reached.")
        if not self.local:
            await asyncio.sleep(max(0, self.last_visit + 1 - monotonic()))
            self.last_visit = monotonic()
        self.visited.add(url)
        self.boundary.expect_document(url)
        response = await cancellable_page_operation(
            self.page, self.page.goto(url, wait_until="domcontentloaded", timeout=30000)
        )
        await self.boundary.check_access()
        self.check()
        if response is None or not 200 <= response.status < 300 or self.page.url != url:
            raise OutputValidationError("steps.result", "Unexpected document or response status.")

    async def collect_listing(self, parent, category):
        initial = url = category["url"]
        reader = listing_reader(self.plan, initial)
        seen = set()
        products = []
        for number in range(1, self.plan.max_pages + 1):
            with self.observe(parent, number) as event:
                if self.pages >= self.plan.max_pages:
                    raise OutputValidationError(
                        "steps.result", "Shared listing page limit reached."
                    )
                check_page_url(initial, url, number, reader, self.domains)
                await self.visit(url)
                rows, nav = await read_listing(self.page, reader, self.plan, self.start.url)
                self.check()
                self.pages += 1
                self.rows += len(rows)
                event.rows_read = len(rows)
                signature = tuple(sorted(row["url"] for row in rows))
                if signature in seen or not rows and (number != 1 or not nav["end"]):
                    raise OutputValidationError(
                        "outputs.listing", "Repeated or unconfirmed empty page."
                    )
                seen.add(signature)
                if self.rows > self.plan.max_items:
                    raise OutputValidationError("steps.result", "Shared listing row limit reached.")
                products.extend((number, i, row) for i, row in enumerate(rows))
                if nav["end"]:
                    event.outcome = "end"
                    return products
                if self.pages >= self.plan.max_pages:
                    raise OutputValidationError(
                        "steps.result", "Shared listing page limit reached."
                    )
                url = nav["url"]
                check_page_url(initial, url, number + 1, reader, self.domains)
                event.outcome = "next"

    async def collect_category(self, parent, category):
        for number, index, row in await self.collect_listing(parent, category):
            path = f"outputs.result.{parent}.{number}.{index}"
            product = self.cache.get(row["url"])
            if product is not None:
                if product["rating"] != row["rating"]:
                    raise RecordConflict(f"{path}.rating", "Conflicting listing ratings.")
                self.inventory.add(category["name"], product, path)
                continue
            with self.observe(parent, number, index) as event:
                await self.visit(row["url"])
                product = await cancellable_page_operation(
                    self.page, read_detail(self.page, self.plan, row, path)
                )
                self.check()
                self.inventory.add(category["name"], product, path)
                self.cache[row["url"]] = product
                event.rows_read = 1
                event.outcome = "detail"

    async def run(self, inputs):
        async with asyncio.timeout(self.step.timeout_seconds):
            for parent, category in enumerate(self.categories):
                await self.collect_category(parent, category)
            self.check()
            return _raw(
                {
                    **self.inventory.report(inputs),
                    "collection": dict(
                        complete=True,
                        stop_reason="end",
                        pages_read=self.pages,
                        listing_rows=self.rows,
                        product_visits=len(self.cache),
                        unique_upcs=len(self.inventory.products),
                    ),
                }
            )
