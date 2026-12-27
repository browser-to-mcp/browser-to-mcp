"""Fetch one reviewed HTML response. Never connect a live frame to the parent page."""

from contextlib import asynccontextmanager
from html.parser import HTMLParser

import httpx

from browser_to_mcp.access.detection import SIGNALS
from browser_to_mcp.http_lookup import policy
from browser_to_mcp.http_lookup.client import LookupError, check_restrictions

MAX_HTML = 256 * 1024
ACCESS_STOPS = {"denied", "sign_in_required", "verification_required", "rate_limited", "payment"}
CSP = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"


class ChildStop(Exception):
    """Only a fixed label may cross the boundary into diagnostics."""

    def __init__(self, trigger):
        self.trigger = trigger


class _MarkupGuard(HTMLParser):
    """Reject automatic navigations before even the offline renderer sees them."""

    def handle_starttag(self, tag, attrs):
        if tag == "meta" and any(
            key == "http-equiv" and (value or "").strip().lower() == "refresh"
            for key, value in attrs
        ):
            raise ChildStop("content")


async def fetch_html(url, budget, verify):
    endpoint = httpx.URL(url)
    if endpoint.scheme != "https":
        raise ChildStop("denied")
    host = endpoint.raw_host.decode("ascii")
    policy.validate_endpoint(url, [host])
    address = await policy.resolve_address(host, endpoint.port or 443)
    request = httpx.Request(
        "GET",
        endpoint.copy_with(host=address),
        headers={
            "Host": endpoint.netloc.decode("ascii"),
            "Accept": "text/html",
            "Accept-Encoding": "identity",
        },
        extensions={"sni_hostname": host},
    )
    # No client's cookies, environment proxies, retries or automatic redirects.
    async with httpx.AsyncHTTPTransport(trust_env=False, retries=0) as transport:
        await verify()
        budget.reserve()
        response = await transport.handle_async_request(request)
        try:
            return await _read(response, budget)
        finally:
            await response.aclose()


async def _read(response, budget):
    headers = response.headers
    if 300 <= response.status_code < 400:
        raise ChildStop("redirect")
    if response.status_code == 429:
        raise ChildStop("rate_limited")
    if response.status_code == 401 or "www-authenticate" in headers:
        raise ChildStop("sign_in_required")
    if "cf-mitigated" in headers:
        raise ChildStop("verification_required")
    if (
        response.status_code != 200
        or "x-frame-options" in headers
        or "frame-ancestors" in headers.get("content-security-policy", "").lower()
    ):
        raise ChildStop("denied")
    if (
        headers.get("content-type", "").split(";")[0].strip().lower() != "text/html"
        or headers.get("content-encoding", "identity").lower() != "identity"
        or "content-disposition" in headers
        or "refresh" in headers
    ):
        raise ChildStop("content")
    data = bytearray()
    async for part in response.aiter_raw():
        budget.remaining -= len(part)
        if budget.remaining < 0 or len(data) + len(part) > MAX_HTML:
            raise ChildStop("budget")
        data.extend(part)
    try:
        text = data.decode("utf-8")
        guard = _MarkupGuard()
        guard.feed(text)
        guard.close()
    except (UnicodeError, AssertionError):
        raise ChildStop("content") from None
    return text


async def _check_document(page):
    # A link to sign in or a script name in the markup is not a login wall.
    # Check the rendered document before sampling rows or traversing children.
    signals = await page.evaluate(SIGNALS)
    if signals["verificationHeading"] or signals["verificationTitle"] or signals["widget"]:
        raise ChildStop("verification_required")
    if signals["loginPrompt"] or await page.locator("input[type=password]").count():
        raise ChildStop("sign_in_required")
    if await page.locator('input[autocomplete^="cc-"],form[action*="payment" i]').count():
        raise ChildStop("payment")
    text = await page.evaluate("""() => {
        const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        let text = document.title;
        while (text.length < 4096 && walk.nextNode()) {
            const node = walk.currentNode;
            if (node.parentElement.closest('script,style,template,nav,footer,a,button,[hidden]'))
                continue;
            text += ' ' + node.data;
        }
        return text.slice(0, 4096);
    }""")
    try:
        check_restrictions(text)
    except LookupError:
        raise ChildStop("denied") from None


@asynccontextmanager
async def isolated_document(browser, url, html):
    """Render a synthetic response at its reviewed URL for relative-link resolution."""
    context = await browser.new_context(
        java_script_enabled=False, service_workers="block", offline=True, accept_downloads=False
    )
    try:
        page = await context.new_page()
        served = False

        async def route_document(route):
            nonlocal served
            request = route.request
            if (
                served
                or request.method != "GET"
                or request.url != url
                or not request.is_navigation_request()
                or request.frame != page.main_frame
            ):
                return await route.abort()
            served = True
            await route.fulfill(
                body=html,
                content_type="text/html; charset=utf-8",
                headers={"Content-Security-Policy": CSP},
            )

        await context.route("**/*", route_document)
        await page.goto(url, wait_until="domcontentloaded")
        if (
            not served
            or page.url != url
            or await page.locator(
                'meta[http-equiv="refresh" i],base,object,embed,iframe[srcdoc]'
            ).count()
        ):
            raise ChildStop("content")
        await _check_document(page)
        yield page
    finally:
        await context.close()
