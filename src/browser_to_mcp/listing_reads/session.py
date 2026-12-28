"""Per-document state for Playwright subrequests on reviewed public listings."""

import asyncio
from hashlib import sha256
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout

from browser_to_mcp import listing_reads
from browser_to_mcp.access.detection import Event
from browser_to_mcp.access.transport import fetch_public
from browser_to_mcp.policy.requests import refusal
from browser_to_mcp.resources import listing_resource

from .contracts import Profile

PAGE_CHECK_SECONDS = 3
RESTRICTED = 'input[type=password], meta[http-equiv="refresh" i]'


async def _page_check(boundary, page, expected_url: str) -> str | None:
    """Verify one document before spending a request or opening a feed client."""
    navigation = boundary.access
    try:
        async with asyncio.timeout(PAGE_CHECK_SECONDS):
            if not await navigation.inspect(page, strict=True):
                return "restricted_page" if boundary.access_stop else "page_check_failed"
            count = await page.locator(RESTRICTED).count()
    except (TimeoutError, PlaywrightTimeout):
        return "page_check_timeout"
    except PlaywrightError:
        return "page_check_failed"
    if navigation is not boundary.access or page is not boundary.page or page.url != expected_url:
        return "blocked_navigation"
    if type(count) is not int or count < 0:
        return "page_check_failed"
    return "restricted_page" if count or boundary.access_stop else None


class EmptyFeed(ValueError):
    """The reviewed response was fully parsed and contained zero titles."""


class ListingSession:
    def __init__(self, profile: Profile, request_factory, *, batches: int):
        self.profile = profile
        self.factory = request_factory
        self.limit = min(batches, len(profile.requests))
        self.scripts = dict(profile.scripts)
        self.loading = set()
        self.pages = 0
        self.total = None
        self.allowed = 1
        self.pending = False
        self.titles: list[str] = []
        self._title_navigation = None
        self._title_page = None

    def advance(self):
        # An early page prefetch cannot spend the caller's next scroll.
        if self.pages == self.allowed and self.pages < self.limit:
            self.allowed += 1

    def covers(self, rows, fields, *, prefix=False):
        if not self.pages or self.pending:
            return False
        expected = self.titles[: len(rows)] if prefix else self.titles
        if len(rows) != len(expected):
            return False
        # Bind once per snapshot to the reviewed text cell, regardless of its output name.
        identity = [
            name
            for name, field in fields.items()
            if field.selector == self.profile.title_selector
            and field.source == "text"
            and field.text_before is None
        ]
        if not identity or ("title" in fields and "title" not in identity):
            return False
        return all(
            isinstance(row.get(name), str) and " ".join(row[name].split()) == title
            for row, title in zip(rows, expected, strict=True)
            for name in identity
        )

    async def handle(self, route, boundary):
        request = route.request
        try:
            if request.frame.url != self.profile.page:
                boundary.deny("blocked_navigation")
                return await route.abort()
            elif request.resource_type == "script" and request.method == "GET":
                digest = self.scripts.get(request.url)
                if (
                    digest is not None
                    and request.url not in self.loading
                    and request.post_data_buffer is None
                ):
                    self.loading.add(request.url)
                    return await self._send(route, boundary, request.url, script=digest)
            elif request.resource_type in {"fetch", "xhr"}:
                if not self.pending and not self.scripts and self.pages < self.allowed:
                    expected = self.profile.requests[self.pages]
                    if expected.matches(request):
                        self.pending = True
                        await boundary.check_access()
                        if boundary.access_stop or boundary.failure or boundary.closing:
                            return await route.abort()
                        return await self._send(route, boundary, expected.url, read=expected)
            if code := refusal(request, self.profile):
                boundary.access.refused_method(request.method, request.url)
                boundary.deny(code)
        except (PlaywrightError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
            boundary.deny("listing_response")
        resource = listing_resource(request.url, request.resource_type, self.profile.page)
        if resource:
            boundary.note_block(resource, request.method)
        await route.abort()

    async def read_titles(self, boundary):
        """Read one reviewed feed privately, without giving the page its response."""
        page = boundary.page
        navigation = boundary.access
        try:
            if (
                not boundary.feed_only
                or boundary.reads is not self
                or self.pending
                or self.pages
                or self.scripts
                or not self.profile.supports_title_feed
                or boundary.access.status != 200
            ):
                raise ValueError("Feed unavailable")
            if code := await _page_check(boundary, page, self.profile.page):
                boundary.deny(code)
                raise ValueError("Feed unavailable")
            self.pending = True
            if boundary.requests_left is not None:
                if not boundary.requests_left:
                    boundary.deny("request_limit")
                    raise ValueError("Request limit reached")
                boundary.requests_left -= 1
            read = self.profile.requests[0]
            if boundary.evaluation_feed is not None:
                if not listing_reads.matches(self.profile.key, self.profile.page):
                    raise ValueError("Listing profile changed")
                titles, self.total = self.profile.batch(boundary.evaluation_feed, 0)
                self.titles.extend(titles)
                self.pages += 1
                self.pending = False
            elif boundary.native_listing:
                await boundary.native_listing.read()
            else:
                await self._send(None, boundary, read.url, read=read)
            self._title_navigation = navigation
            self._title_page = page
            return await self.verified_titles(boundary)
        except (PlaywrightError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
            boundary.deny("listing_response")
            raise

    async def verified_titles(self, boundary):
        """Recheck a title batch without giving a retrieval a second network request."""
        if self._title_page is None or self._title_page is not boundary.page:
            boundary.deny("blocked_navigation")
            raise ValueError("Unverified page")
        if code := await _page_check(boundary, self._title_page, self.profile.page):
            boundary.deny(code)
            raise ValueError("Final page check failed")
        if (
            not boundary.feed_only
            or boundary.reads is not self
            or self._title_navigation is not boundary.access
            or self.pages != 1
            or self.pending
            or boundary.failure
            or boundary.closing
            or not listing_reads.matches(self.profile.key, self.profile.page)
        ):
            boundary.deny("listing_response")
            raise ValueError("Unverified listing")
        if not self.titles:
            boundary.deny("listing_response")
            raise EmptyFeed("Unverified listing")
        return [{"title": title} for title in self.titles]

    async def _send(self, route, boundary, url, *, script=None, read=None):
        # Use an isolated, single-use Playwright request context. Never forward
        # cookies, headers or body bytes supplied by the page.
        page = urlsplit(self.profile.page)
        origin = f"{page.scheme}://{page.netloc}"
        headers = {"Origin": origin}
        if read and read.body:
            headers["Content-Type"] = "application/json"
        navigation = boundary.access
        status = None
        client = await self.factory.new_context()
        try:

            async def send(timeout):
                if route is None and (
                    boundary.closing
                    or boundary.failure
                    or boundary.access_stop
                    or boundary.access is not navigation
                    or boundary.page.is_closed()
                    or boundary.page.url != self.profile.page
                    or not listing_reads.matches(self.profile.key, self.profile.page)
                ):
                    raise ValueError("Listing access changed")
                return await client.fetch(
                    url,
                    method=read.method if read else "GET",
                    data=read.body if read else None,
                    headers=headers,
                    timeout=timeout,
                    max_redirects=0,
                    max_retries=0,
                )

            if read and read.method == "GET" and self.pages == 0:
                response = await fetch_public(
                    boundary, send, timeout_ms=10000, page_url=self.profile.page
                )
            else:
                response = await send(10000)
            status = response.status
            mime = response.headers.get("content-type", "").partition(";")[0].lower().strip()
            if (
                response.status != 200
                or "attachment" in response.headers.get("content-disposition", "").lower()
            ):
                raise ValueError("Unexpected status or download")
            body = await response.body()
            limit = (2 if read and read.method == "GET" else 1) * 1024 * 1024
            if len(body) > limit:
                raise ValueError("Response too large")
            reply = {"content-type": mime}
            if script:
                if (
                    mime not in {"text/javascript", "application/javascript"}
                    or sha256(body).hexdigest() != script
                ):
                    raise ValueError("Unreviewed script")
                del self.scripts[url]
            else:
                if mime not in {"application/json", "application/graphql-response+json"}:
                    raise ValueError("Expected JSON")
                if urlsplit(url).netloc != page.netloc or urlsplit(url).scheme != page.scheme:
                    cors = response.headers.get("access-control-allow-origin")
                    if cors not in {"*", origin}:
                        raise ValueError("Cross-origin read denied")
                    reply["access-control-allow-origin"] = cors
                titles, total = self.profile.batch(body, len(self.titles))
                if self.pages and self.total != total:
                    raise ValueError("Listing total changed.")
                self.total = total
                self.titles.extend(titles)
                self.pages += 1
                self.pending = False
            if boundary.failure or boundary.access_stop or boundary.closing:
                if route is None:
                    raise ValueError("Listing interrupted")
                return await route.abort()
            navigation.events.append(
                Event("reviewed_script" if script else "reviewed_read", status)
            )
            if route is not None:
                await route.fulfill(status=200, headers=reply, body=body)
                boundary.observed_resource_types.add(route.request.resource_type)
        except (PlaywrightError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
            navigation.dependency(url, status)
            raise
        finally:
            await client.dispose()
