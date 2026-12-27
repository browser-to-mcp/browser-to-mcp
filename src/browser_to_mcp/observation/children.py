"""One bounded traversal, used unchanged during inspection, preview and replay."""

import asyncio
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from importlib.resources import files
from urllib.parse import urlsplit

import httpx
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from .child_document import ACCESS_STOPS, ChildStop, fetch_html, isolated_document
from .frames import EMBEDDINGS, MAX_FRAMES, FrameBlocked
from .permissions import MAX_DEPTH, MAX_DOCUMENTS
from .shadow_dom import snapshot_script, with_components

SLOTS = files(__package__).joinpath("slots.js").read_text("utf-8")
CAPTURE = snapshot_script()
CHILD_SECONDS = 3
TOTAL_SECONDS = 10


@dataclass
class Budget:
    charge: Callable[[], None] | None
    remaining: int = 1024 * 1024
    requests: int = 0
    elements: int = 0

    def reserve(self):
        if self.requests >= MAX_DOCUMENTS or self.remaining <= 0:
            raise ChildStop("budget")
        if self.charge:
            self.charge()
        self.requests += 1


async def _wait_for_slots(page, rules):
    """Give lazy embeds a short chance to acquire a src. Never navigate them."""
    try:
        await page.wait_for_function(
            with_components("""selectors => {
                const frames = composed.frames();
                return selectors.every(selector => {
                    const frame = frames.find(node => node.matches(selector));
                    return frame?.getAttribute('src')?.trim() && frame.src !== 'about:blank';
                });
            }"""),
            arg=[r.selector for r in rules],
            timeout=750,
        )
    except PlaywrightTimeoutError:
        for rule in rules:
            if not await page.locator(rule.selector).count():
                raise ChildStop("missing") from None
        raise ChildStop("blank") from None


class FrameReader:
    def __init__(self, frames, rules, charge, check_access, stopped):
        self.frames = frames
        self.rules = rules
        self.budget = Budget(charge)
        self.check_access = check_access
        self.stopped = stopped
        self.remaining = TOTAL_SECONDS
        self.refused = None
        self.host = None

    async def inspect(self, page):
        documents = []

        async def sample(document, config, index):
            if document != page:
                snapshot = await document.evaluate(CAPTURE, False)
                if snapshot.get("clipped") or snapshot.get("has_password"):
                    raise ChildStop("content")
                documents.append({"rule": index, **snapshot})
            return [], None

        await self._run(page, sample, None, TOTAL_SECONDS)
        return documents

    async def extract(self, page, step, output, sampled_groups):
        from browser_to_mcp.records import extract_record_snapshot

        async def extract(document, config, index):
            main = document == page
            local = step if main else step.model_copy(update={"selector": "body", "paging": None})
            groups = sampled_groups
            if not main:
                view = await document.evaluate(CAPTURE, False)
                if view["clipped"] or view["has_password"]:
                    raise ChildStop("content")
                groups = view.get("sampled_groups")
            return await extract_record_snapshot(
                document,
                local,
                output,
                previous_count=0,
                sampled_groups=groups,
                branch=bool(config["rules"]),
                static_child=not main,
            )

        rows, nav = await self._run(page, extract, step, step.timeout_seconds)
        if len(rows) > output.max_items:
            from browser_to_mcp.records import RecordExtractionError

            raise RecordExtractionError(f"outputs.{step.id}", "row_limit")
        return rows, nav

    async def _verify_access(self):
        await self.check_access()
        if self.stopped():
            raise FrameBlocked

    async def _run(self, page, read, step, timeout):
        loop = asyncio.get_running_loop()
        start = loop.time()
        self.host = None
        try:
            async with asyncio.timeout(min(timeout, self.remaining)):
                await self._verify_access()
                return await self._visit(page, page.url, read, step, self._verify_access, (), None)
        except ChildStop as error:
            trigger = error.trigger
        except (TimeoutError, PlaywrightTimeoutError, httpx.TimeoutException):
            trigger = "timeout"
        except (httpx.HTTPError, OSError, PlaywrightError):
            trigger = "network"
        finally:
            self.remaining -= loop.time() - start
        self.frames.record(
            "access_check" if trigger in ACCESS_STOPS else "uncertain", self.host, trigger=trigger
        )
        raise FrameBlocked

    async def _html(self, rule, verify, *, allow_partial):
        """Carry a refusal through preview and execution without another request."""
        self.host = urlsplit(rule.url).hostname
        await verify()
        if not self.refused:
            try:
                return await fetch_html(rule.url, self.budget, verify)
            except ChildStop as error:
                if not allow_partial or error.trigger not in ACCESS_STOPS | {"redirect"}:
                    raise
                self.refused = error.trigger
            except ValueError:
                raise ChildStop("denied") from None
        if not allow_partial:
            raise ChildStop("order")
        self.frames.truncated(self.host, self.refused)
        return None

    def _check_slots(self, state, rules, child):
        if "error" in state:
            trigger = state["error"]
            raise ChildStop(trigger if trigger in ("order", "changed") else "identity")
        self.budget.elements += len(state["evidence"])
        if self.budget.elements > MAX_FRAMES:
            raise ChildStop("budget")
        self.frames.check(state["evidence"], child=child)
        if sorted(slot["index"] for slot in state["slots"]) != list(range(len(rules))):
            raise ChildStop("missing")

    async def _visit(self, page, url, read, step, verify_parent, ancestors, index):
        if url in ancestors or len(ancestors) > MAX_DEPTH:
            raise ChildStop("budget")
        rules = [rule for rule in self.rules if rule.parent_url == url]
        if not ancestors and (not rules or any(rule.url == url for rule in self.rules)):
            raise ChildStop("changed")
        config = {
            "parent": url,
            "limit": MAX_FRAMES,
            "rules": [rule.model_dump() for rule in rules],
            "area": ("body" if ancestors else step.selector) if step else None,
            "rows": step.record.rows if step else None,
        }
        if rules and not ancestors:
            await _wait_for_slots(page, rules)
        handle = await page.evaluate_handle(
            with_components(f"config => ({SLOTS})(config, {EMBEDDINGS})"), config
        )
        try:
            state = await handle.evaluate("describe => describe()")
            self._check_slots(state, rules, child=bool(ancestors))

            async def verify():
                await verify_parent()
                if page.url != url or await handle.evaluate("describe => describe()") != state:
                    raise ChildStop("identity")

            rows, navigation = await read(page, config, index)
            if step and len(rows) != state["length"]:
                raise ChildStop("identity")
            merged = []
            cursor = 0
            for slot in state["slots"]:
                position = slot["before"]
                merged.extend(rows[cursor:position])
                cursor = position
                rule = rules[slot["index"]]
                # During inspection we can defer placement. Any subsequent read
                # must prove all rows precede the single unread document.
                allow_partial = (
                    self.frames.allow_prefix
                    and not ancestors
                    and len(rules) == 1
                    and (step is None or (position > 0 and position == len(rows)))
                )
                async with asyncio.timeout(CHILD_SECONDS):
                    html = await self._html(rule, verify, allow_partial=allow_partial)
                    if html is None:
                        break
                    async with isolated_document(page.context.browser, rule.url, html) as child:
                        extra, _ = await self._visit(
                            child,
                            rule.url,
                            read,
                            step,
                            verify,
                            (*ancestors, url),
                            self.rules.index(rule),
                        )
                    merged.extend(extra)
                self.frames.record("listing", urlsplit(rule.url).hostname, read=True)
            if rules and step and await read(page, config, index) != (rows, navigation):
                raise ChildStop("identity")
            await verify()
            merged.extend(rows[cursor:])
            if navigation is not None and not ancestors:
                # Only parent rows exist in the live DOM that can be advanced.
                navigation["parent_count"] = len(rows)
            return merged, navigation
        finally:
            with suppress(PlaywrightError):
                await handle.evaluate("describe => describe.stop()")
            with suppress(PlaywrightError):
                await handle.dispose()
