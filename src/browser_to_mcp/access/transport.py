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
            try:
                wait = await pause(
                    attempt, response.status, response.headers, await response.body()
                )
            except BaseException:
                await response.dispose()
                raise
            if not wait:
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
    return await send(timeout)
