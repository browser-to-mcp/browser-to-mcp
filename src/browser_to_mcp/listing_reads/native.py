"""One exact document and at most one approved feed in one script-free Chromium page.

Fetch pauses requests before dispatch and responses before Chromium can follow
redirects or parse HTML. The engine alone sees the validated JSON body.
"""

import base64
from contextlib import suppress
from urllib.parse import urlsplit

from playwright.async_api import Error as BrowserError

from browser_to_mcp import listing_reads
from browser_to_mcp.access.detection import Event, Navigation, safe_host
from browser_to_mcp.access.transport import record_denial
from browser_to_mcp.knowledge.profiles import public_url

MAX_BYTES = 2 << 20
DOCUMENT_HEADERS = {
    "content-type",
    "content-encoding",
    "content-length",
    "content-security-policy",
    "x-content-type-options",
    "content-language",
}
RESTRICTED_HEADERS = {
    "cf-mitigated",
    "www-authenticate",
    "proxy-authenticate",
    "content-disposition",
    "refresh",
    "location",
    "x-kernel-proxy-error",
}


def eligible(profile) -> bool:
    """Do not use a page permission as an implicit feed grant."""
    if profile.scripts or len(profile.requests) != 1:
        return False
    read = profile.requests[0]
    page, feed = urlsplit(profile.page), urlsplit(read.url)
    return (
        read.method == "GET"
        and read.resource == "fetch"
        and page.scheme == feed.scheme == "https"
        and page.netloc != feed.netloc
        and page.netloc == page.hostname
        and feed.netloc == feed.hostname
    )


async def _json_bytes(cdp, key):
    stream = await cdp.send("Fetch.takeResponseBodyAsStream", {"requestId": key})
    handle = stream["stream"]
    data = bytearray()
    try:
        while True:
            size = min(512 * 1024, MAX_BYTES + 1 - len(data))
            chunk = await cdp.send("IO.read", {"handle": handle, "size": size})
            part = chunk["data"]
            data.extend(
                base64.b64decode(part, validate=True)
                if chunk.get("base64Encoded")
                else part.encode()
            )
            if len(data) > MAX_BYTES or (not part and not chunk["eof"]):
                raise ValueError("Invalid listing stream")
            if chunk["eof"]:
                return bytes(data)
    finally:
        await cdp.send("IO.close", {"handle": handle})


class NativeListing:
    def __init__(self, boundary, *, document=None):
        self.boundary = boundary
        self.session = boundary.reads
        self.profile = self.session.profile if self.session else None
        self.document = self.profile.page if self.profile else document
        self.url = self.profile.requests[0].url if self.profile else None
        self.origin = "https://" + urlsplit(self.document).netloc
        self.navigation = Navigation(safe_host(self.document))
        self.cdp = None
        self.frame = None
        self.inflight = None
        self.document_ready = False
        self.feed_claimed = False
        self.reading = False

    def _active(self):
        b = self.boundary
        return (
            not b.closing
            and not b.failure
            and not b.access_stop
            and b.access is self.navigation
            and b.reads is self.session
            and not b.page.is_closed()
            and b._pinned_url == self.document
            and (
                (b.feed_only and listing_reads.matches(self.profile.key, self.document))
                if self.profile
                else b._document_only
            )
        )

    async def goto(self, page, url, timeout_ms):
        try:
            await self.attach(page, url)
        except (BrowserError, ValueError, TypeError, KeyError):
            self.boundary.deny("listing_operation")
            raise BrowserError("The listing gate could not start") from None
        response = await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        if not response or response.status != 200 or page.url != url or not self.document_ready:
            self.boundary.deny("listing_response")
        return response

    async def attach(self, page, url):
        b = self.boundary
        if (
            self.cdp
            or page is not b.page
            or url != self.document
            or (self.profile and not eligible(self.profile))
            or not b._pending
            or b._pinned_url != url
            or b._has_document
        ):
            raise ValueError("Invalid feed page")
        public_url(url)
        if self.profile:
            public_url(self.url)
        b.access = self.navigation
        if not self._active():
            raise ValueError("Listing changed")
        self.cdp = await page.context.new_cdp_session(page)
        tree = await self.cdp.send("Page.getFrameTree")
        self.frame = tree["frameTree"]["frame"]["id"]
        if not self.frame:
            raise ValueError("Missing browser frame")
        self.cdp.on("Fetch.requestPaused", self.paused)
        await self.cdp.send("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})

    async def paused(self, event):
        b = self.boundary
        key = event["requestId"]
        try:
            kind = event["resourceType"]
            if b.closing or b.failure or b.access_stop:
                pass
            elif event.get("frameId") != self.frame or event.get("redirectedRequestId"):
                b.deny("blocked_navigation")
            elif "responseErrorReason" in event:
                b.deny("network_error")
            elif "responseStatusCode" in event:
                await self._response(event)
                return
            elif kind == "Document" or (self.url and event["request"]["url"] == self.url):
                await self._request(event)
                return
            # All other assets and page-initiated requests are discarded locally.
        except (BrowserError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
            b.deny("listing_response")
        except Exception:
            b.deny("network_error")
        with suppress(BrowserError):
            await self.cdp.send(
                "Fetch.failRequest", {"requestId": key, "errorReason": "BlockedByClient"}
            )

    async def _request(self, event):
        b = self.boundary
        key, req, kind = event["requestId"], event["request"], event["resourceType"]
        headers = {k.lower(): v for k, v in req["headers"].items()}
        if (
            not self._active()
            or self.inflight
            or req["method"] != "GET"
            or req.get("hasPostData")
            or req.get("postData")
            or req.get("postDataEntries")
            or {"cookie", "authorization", "proxy-authorization"} & headers.keys()
        ):
            raise ValueError("Not an anonymous GET")
        params = {"requestId": key, "interceptResponse": True}
        if kind == "Document":
            if (
                not b._pending
                or b._pinned_url != self.document
                or self.document_ready
                or req["url"] != self.document
                or self.reading
            ):
                b.deny("blocked_navigation")
                raise ValueError("Unexpected navigation")
            b._pending = False
            if b.requests_left is not None:
                if b.requests_left <= 0:
                    b.deny("request_limit")
                    raise ValueError("Request budget exhausted")
                b.requests_left -= 1
        else:
            if (
                not self.profile
                or not self.reading
                or self.feed_claimed
                or not self.session.pending
                or self.session.pages
                or not self.document_ready
                or self.navigation.status != 200
                or b.page.url != self.document
                or req["url"] != self.url
                or kind not in {"Fetch", "XHR"}
                or headers.get("origin") != self.origin
                or headers.get("sec-fetch-mode", "cors") != "cors"
            ):
                raise ValueError("Unexpected feed request")
            self.feed_claimed = True
            params["headers"] = [
                {"name": "Origin", "value": self.origin},
                {"name": "Accept", "value": "application/json"},
            ]
        self.inflight = (key, kind, req["url"])
        await self.cdp.send("Fetch.continueRequest", params)

    async def _response(self, event):
        b = self.boundary
        key, kind = event["requestId"], event["resourceType"]
        if self.inflight != (key, kind, event["request"]["url"]) or not self._active():
            raise ValueError("Unmatched response")
        self.inflight = None
        status, fields = event["responseStatusCode"], event["responseHeaders"]
        headers = {h["name"].lower(): h["value"] for h in fields}
        page = kind == "Document"
        if status == 403:
            record_denial(
                self.navigation,
                headers,
                target="page" if page else "feed",
                attempt=1,
                feed_only=bool(self.profile),
                static=not self.profile,
                field_count=len(fields),
            )
        if page:
            b._main_response(self.navigation, status)
        elif status != 200:
            self.navigation.dependency(self.url, status)
        if 300 <= status < 400:
            b.deny("redirect")
        if status != 200 or RESTRICTED_HEADERS.intersection(headers):
            raise ValueError("Response refused")
        types = [
            h["value"].partition(";")[0].strip().lower()
            for h in fields
            if h["name"].lower() == "content-type"
        ]
        if page:
            if types != ["text/html"]:
                raise ValueError("Expected HTML")
            allowed = [h for h in fields if h["name"].lower() in DOCUMENT_HEADERS]
            policy = (
                "default-src 'none'; base-uri 'none'; style-src 'unsafe-inline'; "
                "form-action 'none'; sandbox"
            )
            if self.profile:
                policy += " allow-same-origin; connect-src https://" + urlsplit(self.url).netloc
            allowed.append({"name": "Content-Security-Policy", "value": policy})
            self.document_ready = True
            await self.cdp.send(
                "Fetch.continueResponse",
                {
                    "requestId": key,
                    "responseCode": 200,
                    "responsePhrase": "OK",
                    "responseHeaders": allowed,
                },
            )
            b.observed_resource_types.add("document")
            return
        origins = [h["value"] for h in fields if h["name"].lower() == "access-control-allow-origin"]
        if (
            not self.reading
            or not self.session.pending
            or types != ["application/json"]
            or len(origins) != 1
            or origins[0] not in ("*", self.origin)
        ):
            self.navigation.dependency(self.url, status)
            raise ValueError("Invalid cross-origin response")
        body = await _json_bytes(self.cdp, key)
        titles, total = self.profile.batch(body, 0)
        if not self._active() or b.page.url != self.document or not self.reading:
            raise ValueError("Page or approval changed")
        self.session.titles, self.session.total = titles, total
        self.session.pages, self.session.pending = 1, False
        self.navigation.events.append(Event("reviewed_read", 200))
        await self.cdp.send(
            "Fetch.fulfillRequest",
            {
                "requestId": key,
                "responseCode": 200,
                "body": "",
                "responseHeaders": [
                    {"name": "Access-Control-Allow-Origin", "value": origins[0]},
                    {"name": "Content-Type", "value": "application/json"},
                    {"name": "Cache-Control", "value": "no-store"},
                ],
            },
        )

    async def read(self):
        page = self.boundary.page
        if (
            not self._active()
            or not self.document_ready
            or self.reading
            or page.url != self.document
        ):
            raise ValueError("Unverified page")
        self.reading = True
        try:
            async with page.expect_request(lambda r: r.url == self.url, timeout=5000) as pending:
                await page.evaluate(
                    """url => {
                    void fetch(url, {credentials: 'omit', mode: 'cors', redirect: 'error',
                                     referrerPolicy: 'no-referrer'});
                }""",
                    self.url,
                )
            response = await (await pending.value).response()
            if not response or response.status != 200 or self.session.pages != 1:
                raise ValueError("Feed unavailable")
        finally:
            self.reading = False
