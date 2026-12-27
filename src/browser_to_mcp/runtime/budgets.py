"""Expose the same caller-adjustable limits to the CLI, MCP and replay."""

from dataclasses import dataclass

from browser_to_mcp.models import Workflow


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
