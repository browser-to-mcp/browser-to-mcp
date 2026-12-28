"""Retry a failed transport read within the original browser request budget."""

import asyncio
import re
from collections.abc import Mapping
from typing import Literal

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as BrowserTimeout

from browser_to_mcp import listing_reads

from . import retry
from .detection import Denial, Event, Navigation

_CONNECTION = re.compile(r"\b(?:ECONNRESET|ETIMEDOUT|EAI_AGAIN|socket hang up)\b")


def denial_length(headers, field_count: int | None) -> str:
    """Use the original fields so a duplicate cannot masquerade as an empty denial."""
    if field_count is not None and field_count != len(headers):
        return "duplicate_headers"
    if "transfer-encoding" in headers or "content-length" not in headers:
        return "unknown_length"
    if headers["content-length"] != "0":
        return "nonzero_or_invalid"
    return "empty"


def denial_indication(headers) -> str:
    if headers.get("x-kernel-proxy-error") == "network_policy_denied":
        return "provider_denied"
    if headers.get("cf-mitigated") == "challenge":
        return "verification_required"
    if "www-authenticate" in headers:
        return "authentication_requested"
    return "unknown"


def record_denial(
    navigation: Navigation,
    headers: Mapping[str, str],
    *,
    target: Literal["page", "feed"],
    attempt: int,
    feed_only: bool,
    static: bool = False,
    field_count: int | None = None,
    body_nonempty: bool = False,
) -> None:
    """Record one terminal 403 without storing headers, response text or URLs."""
    length = "nonempty" if body_nonempty else denial_length(headers, field_count)
    if attempt > 1:
        reason = "a 403 after a retry is final"
    elif static:
        reason = "static reads stop on 403"
    elif feed_only:
        reason = "feed-only reads stop on 403"
    elif (retry.STOP_HEADERS | {"retry-after"}).intersection(headers):
        reason = "response headers prevent retry"
    elif body_nonempty:
        reason = "403 response was not empty"
    elif length != "empty":
        reason = "empty response not confirmed"
    else:
        reason = "request budget, deadline or page state prevented retry"
    indication = denial_indication(headers)
    navigation.denial = Denial(
        target,
        indication,
        f"{target} attempts={attempt}, retries={attempt - 1}, {reason}, "
        f"body={length}, indication={indication}",
    )


async def fetch_public(boundary, send, *, timeout_ms, page_url=None):
    navigation = boundary.access
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout_ms / 1000
    target = "feed" if page_url else "page"

    def stopped(attempt, response, *, body=None):
        record_denial(
            navigation,
            response.headers,
            target=target,
            attempt=attempt,
            feed_only=boundary.feed_only,
            field_count=len(response.headers_array),
            body_nonempty=bool(body),
        )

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
            if response.status == 403 and (
                boundary.feed_only
                or attempt > 1
                or denial_length(response.headers, len(response.headers_array)) != "empty"
                or (retry.STOP_HEADERS | {"retry-after"}).intersection(response.headers)
            ):
                stopped(attempt, response)
                return response
            try:
                body = await response.body()
                wait = await pause(attempt, response.status, response.headers, body)
            except BaseException:
                await response.dispose()
                raise
            if not wait:
                if response.status == 403:
                    stopped(attempt, response, body=body)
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
        stopped(attempt + 1, final)
    return final
