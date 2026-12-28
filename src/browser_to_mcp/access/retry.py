"""Transport policy for one anonymous listing GET. Never replay a workflow step."""

import logging
import math
import time
from email.utils import parsedate_to_datetime
from http import HTTPStatus

DELAYS = (2, 5)
MAX_WAIT = 10
TRANSIENT = {408, 429, 502, 503, 504}
STOP_HEADERS = {
    "cf-mitigated",
    "www-authenticate",
    "proxy-authenticate",
    "set-cookie",
    "location",
    "content-disposition",
    "x-kernel-proxy-error",
    "refresh",
}


def _retry_after(value: str) -> int | None:
    value = value.strip()
    if value.isascii() and value.isdecimal() and len(value) <= 10:
        return int(value)
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is not None:
            return math.ceil(date.timestamp() - time.time())
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    return None


def delay(attempt: int, status: int | None, headers, body: bytes = b"") -> int | None:
    """None status means a caller-confirmed transient connection failure."""
    if attempt not in (1, 2) or STOP_HEADERS.intersection(headers):
        return None
    wait = DELAYS[attempt - 1]
    if status is None:
        return wait
    if status == 403:
        # No retry of a denial message, and never more than one recheck.
        if attempt != 1 or body or "retry-after" in headers:
            return None
    elif status not in TRANSIENT:
        return None
    elif body.strip().lower() not in {
        b"",
        HTTPStatus(status).phrase.lower().encode(),
        f"{status} {HTTPStatus(status).phrase}".lower().encode(),
    }:
        # A gateway can serve a login screen or verification page with a 503.
        return None
    if "retry-after" in headers:
        seconds = _retry_after(headers["retry-after"])
        if seconds is None or seconds > MAX_WAIT:
            return None
        wait = max(wait, seconds)
    elif status == 429:
        return None
    return wait


def record(attempt: int, status: int | None, seconds: int) -> None:
    logging.getLogger(__name__).info(
        "Public listing GET attempt %d, previous=%s, delay=%ds",
        attempt,
        status or "connection_error",
        seconds,
    )
