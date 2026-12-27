"""Bounded numbered links and recycled batches on a protected browser page."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from importlib.resources import files
from time import monotonic
from urllib.parse import parse_qsl, urlsplit

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from browser_to_mcp.browser_policy import request_violation
from browser_to_mcp.models import MAX_LISTING_SCAN_ROWS, MAX_RECORD_BYTES, MAX_RECORD_ROWS
from browser_to_mcp.observation.shadow_dom import uses_components, with_components
from browser_to_mcp.operations.collection import Collection, CollectionFailure
from browser_to_mcp.records import cancellable_page_operation, extract_record_snapshot
from browser_to_mcp.structured_outputs import (
    OutputValidationError,
    validate_record_output,
)
from browser_to_mcp.tracing import TracePage


class PagingPermissionError(OutputValidationError):
    """A Next address refused by the shared policy before navigation."""


def _fingerprint(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _fail(step, message):
    raise OutputValidationError(f"steps.{step.id}.paging", message)


def _query(url):
    return parse_qsl(url.query, keep_blank_values=True, max_num_fields=100)


def check_page_url(initial_url, target_url, page_number, step, allowed_domains):
    """Require the original origin/filters and the exact next numbered page."""
    if len(target_url) > 4096:
        _fail(step, "The page address is too long.")
    violation = request_violation(target_url, "GET", allowed_domains, navigation=True)
    if violation:
        raise PagingPermissionError(f"steps.{step.id}.paging", violation.message)
    initial, target = urlsplit(initial_url), urlsplit(target_url)
    if (initial.scheme, initial.netloc) != (target.scheme, target.netloc) or target.fragment:
        _fail(step, "The next page changed its origin or added a fragment.")
    paging = step.paging
    if paging.mode:
        if target_url != initial_url:
            _fail(step, "In-place collection changed the listing address.")
        return
    try:
        original_query, target_query = _query(initial), _query(target)
    except ValueError:
        _fail(step, "The page address has too many query fields.")
    if paging.page_parameter:
        key = paging.page_parameter
        original_numbers = [v for k, v in original_query if k == key]
        expected = [] if page_number == 1 and not original_numbers else [str(page_number)]
        if original_numbers not in ([], ["1"]):
            _fail(step, "Collection must start at page one.")
        if [v for k, v in target_query if k == key] != expected or target.path != initial.path:
            _fail(step, "The next link did not advance to the expected page.")
        original_query = [(k, v) for k, v in original_query if k != key]
        target_query = [(k, v) for k, v in target_query if k != key]
    else:
        expected_path = (
            initial.path
            if page_number == 1
            else paging.page_path.replace("{page}", str(page_number))
        )
        if target.path != expected_path:
            _fail(step, "The next link changed the reviewed page path.")
    if Counter(original_query) != Counter(target_query):
        _fail(step, "The next page changed or dropped the original filters.")


def _raw_rows(rows):
    # The standard output processor still performs the final closed-schema validation.
    return [
        {
            key: value if value is None or isinstance(value, str) else json.dumps(value)
            for key, value in row.items()
        }
        for row in rows
    ]


async def _snapshot(page, step, output, previous, frames, groups, check_boundary, number):
    """Wait for a new window or a verified end, even if the node count never changes."""
    deadline = monotonic() + step.timeout_seconds
    delay = 0.1
    while True:
        check_boundary()
        raw, navigation = await extract_record_snapshot(
            page,
            step,
            output,
            frames=frames,
            sampled_groups=groups,
            page_number=number,
        )
        if not previous or raw != previous or navigation["end"]:
            return raw, navigation
        if (frames and frames.reader) or monotonic() + 0.1 >= deadline:
            raise CollectionFailure(step, "stalled", "The listing did not advance.")
        # Allow fast updates to settle, then reduce full DOM reads on a slow feed.
        await asyncio.sleep(min(delay, max(0, deadline - monotonic())))
        delay = min(delay * 1.5, 0.8)


async def _advance_listing(page, step, previous_count, *, listing_edge=False, embedded=False):
    """Recheck the control and advance once without accepting workflow JavaScript."""
    config = {
        "area": step.selector,
        "rows": step.record.rows,
        "paging": step.paging.browser_config(),
        "previousCount": previous_count,
        "listingEdge": listing_edge,
        "components": uses_components(step),
    }
    script = files("browser_to_mcp").joinpath("listing_advance.js").read_text("utf-8")
    if config["components"]:
        script = with_components(script)
    error = await cancellable_page_operation(page, page.evaluate(script, config))
    if error == "ambiguous_paging":
        raise CollectionFailure(step, "ambiguous", "Multiple listing controls matched.")
    if error:
        _fail(step, "The reviewed listing could not advance safely.")
    if embedded:
        # Capture new frame identities only after the parent advances. Child rows
        # are never injected into the page, so they cannot signal DOM growth.
        await cancellable_page_operation(
            page,
            page.wait_for_function(
                with_components("""({area, rows, paging, previousCount}) => {
                    const root = composed.query(document, area)[0];
                    return root && (composed.query(root, rows).length !== previousCount ||
                        (paging.end_selector && composed.query(document, paging.end_selector)
                            .some(el => el.checkVisibility({opacityProperty:true}))));
                }"""),
                arg=config,
                timeout=step.timeout_seconds * 1000,
            ),
        )


async def collect_pages(
    page,
    step,
    output,
    allowed_domains,
    check_boundary,
    evidence,
    limit=None,
    *,
    count=None,
    reads=None,
    frames=None,
    before_advance=None,
    expect_document=None,
    resume=None,
    check_access=None,
    sampled_groups=None,
):
    """Return bounded raw outputs; failures/cancellation never return partial records."""
    initial_url = page.url
    in_place = step.paging.mode is not None
    previous = []
    rows = []
    collection = Collection(step)
    page_number = 1
    current_count = 0
    page_started = monotonic()
    batch_limit = step.paging.max_pages if limit is None else limit
    target = output.max_items if count is None else count
    if (
        type(batch_limit) is not int
        or not 1 <= batch_limit <= step.paging.max_pages
        or type(target) is not int
        or not 1 <= target <= output.max_items
    ):
        _fail(step, "The requested amount exceeds the reviewed limits.")
    if step.paging.continuation != (resume is not None):
        _fail(step, "Continuation requires a verified replay scope.")
    per_page = output.model_copy(
        update={"max_items": MAX_LISTING_SCAN_ROWS if in_place else MAX_RECORD_ROWS}
    )

    def record(outcome, rows_read, failure_reason=None):
        evidence.append(
            TracePage(
                page_number=page_number,
                rows_read=rows_read,
                unique_seen=len(collection.seen),
                valid_matches=collection.matched,
                failure_reason=failure_reason,
                records_collected=len(rows),
                outcome=outcome,
                duration_seconds=max(0, monotonic() - page_started),
            )
        )

    try:
        async with asyncio.timeout(step.paging.timeout_seconds):
            check_page_url(initial_url, initial_url, 1, step, allowed_domains)
            while True:
                if check_access and page_number > 1:
                    await check_access()
                check_boundary()
                before = page.url
                raw, navigation = await _snapshot(
                    page,
                    step,
                    per_page,
                    previous,
                    frames,
                    sampled_groups if page_number == 1 else None,
                    check_boundary,
                    page_number,
                )
                if check_access:
                    await check_access()
                check_boundary()
                check_page_url(initial_url, page.url, page_number, step, allowed_domains)
                if page.url != before:
                    _fail(step, "The page changed during collection.")
                if reads and not reads.covers(raw, step.record.fields):
                    _fail(step, "Rendered rows do not match the reviewed listing response.")
                converted = validate_record_output(raw, per_page, None, f"outputs.{step.id}")
                if not converted and (page_number != 1 or not navigation["end"]):
                    _fail(step, "An empty page cannot prove this collection is complete.")
                if resume and not resume.observe(page_number, converted, navigation):
                    collection.changed()
                prior_count = collection.inspected
                prior_unique = len(collection.seen)
                additions = collection.consume(converted, navigation)
                current_count = collection.inspected - prior_count
                if in_place:
                    previous = raw
                before_checkpoint = resume is not None and page_number < resume.batch
                if before_checkpoint:
                    # Reaching the offset earlier means the original read would have
                    # stopped in a different batch. Never collect rows from this prefix.
                    if len(collection.seen) >= resume.offset:
                        collection.changed()
                    additions = []
                elif resume and page_number == resume.batch:
                    if len(collection.seen) < resume.offset:
                        collection.changed()
                    additions = additions[resume.offset - prior_unique :]
                room = target - len(rows)
                rows.extend(additions[:room])
                if len(_fingerprint(rows).encode()) > MAX_RECORD_BYTES:
                    _fail(step, "The combined result exceeded the JSON size limit.")
                # Check the link even when a budget means it will not be followed.
                if not in_place and not navigation["end"]:
                    check_page_url(
                        initial_url, navigation["url"], page_number + 1, step, allowed_domains
                    )
                truncated = len(additions) > room or navigation.get("truncated")
                if navigation["end"] and not truncated:
                    reason = "end"
                elif count is not None and len(rows) == count:
                    reason = "requested_count"
                elif truncated or len(rows) == output.max_items:
                    reason = "record_limit"
                elif (in_place or resume) and count is None:
                    reason = "first_page"
                elif page_number == batch_limit:
                    reason = "page_limit"
                else:
                    reason = "next"
                if before_checkpoint and reason != "next":
                    collection.changed()
                record(reason, current_count)
                if reason != "next":
                    status = {
                        "pages_read": str(page_number),
                        "complete": "true" if reason == "end" else "false",
                        "stop_reason": reason,
                    }
                    if resume:
                        more = len(additions) > room or (
                            not navigation["end"]
                            and page_number < batch_limit
                            and not navigation.get("truncated")
                        )
                        status["next_cursor"] = (
                            resume.issue(page_number, len(rows))
                            if reason == "requested_count" and more
                            else None
                        )
                    return _raw_rows(rows), status
                # Keep sequential collection polite even on fast pages. This wait remains
                # inside the collection deadline and is cancellable like navigation.
                await asyncio.sleep(max(0, 1 - (monotonic() - page_started)))
                if before_advance:
                    before_advance()
                page_number += 1
                current_count = 0
                page_started = monotonic()
                if in_place:
                    check_boundary()
                    if reads:
                        reads.advance()
                    await _advance_listing(
                        page,
                        step,
                        navigation.get("parent_count", len(previous)),
                        listing_edge=reads is not None,
                        embedded="parent_count" in navigation,
                    )
                    continue
                if expect_document:
                    expect_document(navigation["url"])
                response = await cancellable_page_operation(
                    page,
                    page.goto(
                        navigation["url"],
                        wait_until="domcontentloaded",
                        timeout=step.timeout_seconds * 1000,
                    ),
                )
                check_boundary()
                if response is None or not 200 <= response.status < 300:
                    _fail(step, "The next page returned an unsuccessful response.")
    except BaseException as error:
        # Retain progress on timeout/cancellation too, without storing scraped values.
        cause = getattr(error, "reason", None) if isinstance(error, CollectionFailure) else None
        if isinstance(error, (TimeoutError, PlaywrightTimeoutError)):
            cause = "deadline"
        elif getattr(error, "code", "") == "ambiguous_paging":
            cause = "ambiguous"
        elif getattr(error, "code", "") == "inconsistent_positions":
            cause = "source_changed"
        record(
            "cancelled" if isinstance(error, asyncio.CancelledError) else "failed",
            current_count,
            cause,
        )
        raise
