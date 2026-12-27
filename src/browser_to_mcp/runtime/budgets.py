"""Expose the same caller-adjustable limits to the CLI, MCP and replay."""

from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from browser_to_mcp.models import MAX_LISTING_ROWS, Workflow

MAX_ATTEMPTS = 2
MAX_WEB_REQUESTS = 512


ListingLimit = Annotated[int, Field(strict=True, ge=1, le=MAX_LISTING_ROWS)]


class Budgets(BaseModel):
    model_config = ConfigDict(extra="forbid")

    wall_seconds: Annotated[int, Field(strict=True, ge=1, le=86400)] = 900
    browser_actions: Annotated[int, Field(strict=True, ge=0, le=1000)] = 0
    model_requests: Annotated[int, Field(strict=True, ge=0, le=100)] = 0
    tokens: Annotated[int, Field(strict=True, ge=0, le=1000000)] = 0
    cost_microusd: Annotated[int, Field(strict=True, ge=0, le=100000000)] = 0
    output_bytes: Annotated[int, Field(strict=True, ge=1, le=1048576)] = 262144


def remaining(job, now):
    return {
        **{key: job["budgets"][key] - used for key, used in job["usage"].items()},
        "wall_seconds": max(0, job["deadline"] - now),
        "requests": job.get("requests_left", MAX_WEB_REQUESTS),
    }


def can_correct(job, now):
    """A correction shares the original job's reservations, including waiting time."""
    if job.get("recovery") or job.get("cancel_requested"):
        return False
    left = remaining(job, now)
    client = job.get("generation") == "client"
    # Reinspect in place. A client then needs a fresh browser, navigation and preview.
    actions = 1 + (3 if client else 1) + int(bool(job.get("retrieval")))
    return (
        left["browser_actions"] >= actions
        and left["wall_seconds"] > 0
        and left["output_bytes"] > 0
        and left["requests"] > 0
        and (not job["usage"]["cost_microusd"] or left["cost_microusd"] > 0)
        and (client or (left["model_requests"] > 0 and left["tokens"] > 0))
    )


@dataclass(frozen=True, slots=True)
class InputLimit:
    maximum: int
    default: int | None
    label: str

    def accepts(self, value: object) -> bool:
        return type(value) is int and 1 <= value <= self.maximum


def input_limits(workflow: Workflow) -> dict[str, InputLimit]:
    limits = {}
    if maximum := workflow.listing_limit:
        # Omitting count must never silently opt a caller into traversal.
        limits["count"] = InputLimit(maximum, None, "result count")
    for step in workflow.steps:
        paging = step.paging
        if paging and paging.max_pages_input:
            limits[paging.max_pages_input] = InputLimit(
                paging.max_pages, paging.max_pages, "page limit"
            )
    return limits
