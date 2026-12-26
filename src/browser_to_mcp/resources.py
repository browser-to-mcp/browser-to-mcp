"""Exact, reviewed subresource permissions for read-only listings."""

from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ResourceHost(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    host: str = Field(
        max_length=253,
        pattern=r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$",
    )
    resource_type: Literal["stylesheet", "script", "font", "image", "media", "xhr", "fetch"]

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
        return ResourceHost(host=parsed.hostname, resource_type=kind)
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
