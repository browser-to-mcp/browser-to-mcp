"""Retry a failed transport read within the original browser request budget."""

import asyncio
import re

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as BrowserTimeout

from browser_to_mcp import listing_reads

from . import retry
from .detection import Event

_CONNECTION = re.compile(r"\b(?:ECONNRESET|ETIMEDOUT|EAI_AGAIN|socket hang up)\b")


async def fetch_public(boundary, send, *, timeout_ms, page_url=None):
    navigation = boundary.access
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout_ms / 1000
    target = "feed" if page_url else "page"

    def stopped(attempt, headers=None, body=None):
        # Retain only a fixed explanation, never the response or its headers.
        if attempt > 1:
            reason = "a 403 after a retry is final"
        elif boundary.feed_only:
            reason = "feed-only reads stop on 403"
        elif headers and (retry.STOP_HEADERS.intersection(headers) or "retry-after" in headers):
            reason = "response headers prevent retry"
        elif body:
            reason = "403 response was not empty"
        else:
            reason = "request budget, deadline or page state prevented retry"
        navigation.denial_detail = f"{target} attempts={attempt}, retries={attempt - 1}, {reason}"

    def active():
        return (
            not boundary.closing
            and not boundary.failure
            and navigation is boundary.access
            and not boundary.access_stop
            and not boundary.page.is_closed()
            and (not page_url or boundary.page.url == page_url)
        )

    async def pause(attempt, status=None, headers=None, body=b""):
        wait = retry.delay(attempt, status, headers or {}, body)
        if not wait or boundary.requests_left == 0 or not active() or loop.time() + wait >= end:
            return False
        await asyncio.sleep(wait)
        if page_url and active():
            # A sign-in prompt can replace a listing while its data is pending.
            await boundary.check_access()
        if boundary.requests_left == 0 or not active() or loop.time() >= end:
            return False
        return wait

    timeout = timeout_ms
    for attempt in (1, 2):
        response = None
        try:
            response = await send(timeout)
        except PlaywrightError as error:
            if not isinstance(error, BrowserTimeout) and not _CONNECTION.search(
                str(error).partition("\n")[0]
            ):
                raise
            wait = await pause(attempt)
            if not wait:
                raise
        else:
            if response.status != 403 and response.status not in retry.TRANSIENT:
                return response
            if response.status == 403 and boundary.feed_only:
                stopped(attempt)
                return response
            try:
                body = await response.body()
                wait = await pause(attempt, response.status, response.headers, body)
            except BaseException:
                await response.dispose()
                raise
            if not wait:
                if response.status == 403:
                    stopped(attempt, response.headers, body)
                return response
            await response.dispose()
        if boundary.reads:
            profile = boundary.reads.profile
            if not listing_reads.matches(profile.key, profile.page):
                boundary.deny("listing_response")
        timeout = int((end - loop.time()) * 1000)
        if not active() or boundary.requests_left == 0 or timeout <= 0:
            raise PlaywrightError("Listing transport interrupted")
        if boundary.requests_left is not None:
            boundary.requests_left -= 1
        status = response.status if response is not None else None
        retry.record(attempt + 1, status, wait)
        navigation.events.append(Event(f"retry_{attempt + 1}", status))
        if status == 403:
            break
    final = await send(timeout)
    if final.status == 403:
        stopped(attempt + 1)
    return final
