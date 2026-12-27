"""Exact public document grants. The proposal cannot create or widen these."""

import re
from urllib.parse import unquote, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field

MAX_DEPTH = 3
MAX_DOCUMENTS = 8
SENSITIVE = re.compile(
    r"(?:captcha|challenge|sign[-_ ]?in|login|checkout|payment|oauth|authorize)", re.I
)


class FrameRead(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    parent_url: str = Field(max_length=4096)
    selector: str = Field(pattern=r"^iframe(?:[.#][A-Za-z_][A-Za-z0-9_-]{0,63})?$")
    url: str = Field(max_length=4096)


def validate_frame_reads(rules: list[FrameRead], start: str):
    # Import locally: URL validation depends on the workflow models.
    from browser_to_mcp.http_lookup.policy import validate_endpoint

    parents = {}
    slots = set()
    for rule in rules:
        slot = (rule.parent_url, rule.selector)
        if slot in slots or rule.url == start or rule.url in parents:
            raise ValueError("Each frame and destination must be unique.")
        slots.add(slot)
        parents[rule.url] = rule.parent_url

    for url in [start, *parents]:
        parsed = urlsplit(url)
        if (
            not parsed.hostname
            or "." not in parsed.hostname.rstrip(".")
            or parsed.scheme != "https"
            or not url.isascii()
            or any(c in url for c in "{}\\")
            or SENSITIVE.search(unquote(url))
            or not parsed.path
        ):
            raise ValueError("Frame reads require exact public HTTPS document URLs.")
        validate_endpoint(url, [parsed.hostname])
        try:
            if str(httpx.URL(url)) != url:
                raise ValueError("Use a canonical frame URL.")
        except httpx.InvalidURL:
            raise ValueError("Invalid frame URL.") from None
        for _ in range(MAX_DEPTH):
            if url == start:
                break
            url = parents.get(url)
        if url != start:
            raise ValueError("Frame grants must form a bounded tree rooted at the listing.")
