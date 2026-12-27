"""Exact, reviewed subresource permissions for read-only listings."""

import re
from hashlib import sha256
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def public_name(host: str) -> bool:
    """Check hostname syntax only. Callers must separately validate resolved addresses."""
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    return bool(
        host
        and len(host) <= 253
        and re.fullmatch(rf"(?:{label}\.)+[a-z]{{2,63}}", host)
        and not host.endswith((".internal", ".localhost", ".local", ".home.arpa", ".onion"))
    )


class ResourceHost(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    host: str = Field(
        max_length=253,
        pattern=r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$",
    )
    resource_type: Literal["stylesheet", "script", "font", "image", "media", "xhr", "fetch"]

    script_url_sha256: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def exact_script(self):
        if (self.resource_type == "script") != bool(self.script_url_sha256):
            raise ValueError("Script permissions require one exact observed URL fingerprint.")
        return self

    @field_validator("host")
    @classmethod
    def valid_host(cls, host: str) -> str:
        if "." not in host and host != "localhost":
            raise ValueError("Use an exact hostname.")
        return host


def listing_resource(url: str, kind: str, page_url: str) -> ResourceHost | None:
    """Only standard HTTPS endpoints, or local development on both sides."""
    try:
        parsed = urlsplit(url)
        local = {"localhost", "127.0.0.1"}
        if not (
            (parsed.scheme == "https" and parsed.port in (443, None))
            or (
                parsed.scheme == "http"
                and parsed.hostname in local
                and urlsplit(page_url).hostname in local
            )
        ):
            return None
        digest = sha256(url.encode()).hexdigest() if kind == "script" else None
        return ResourceHost(host=parsed.hostname, resource_type=kind, script_url_sha256=digest)
    except ValueError:
        return None


MAX_BLOCKED_RESOURCES = 32


class BlockedResource(ResourceHost):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE", "other"]


def note_block(records: list[BlockedResource], item: BlockedResource) -> None:
    """Deduplicate across requests and phases, retaining a fatal refusal at capacity."""
    if item in records:
        return
    if len(records) >= MAX_BLOCKED_RESOURCES:
        if item.method == "GET":
            return
        records.pop()
    records.append(item)
