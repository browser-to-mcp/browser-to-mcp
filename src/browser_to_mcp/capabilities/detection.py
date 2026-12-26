"""Observation hints are evidence for planning, never authority to access a resource."""

from collections import Counter
from dataclasses import dataclass
from typing import Literal

from browser_to_mcp.observation.accessibility import AccessibleNode


@dataclass(frozen=True, slots=True)
class ListingSignals:
    state: Literal["busy", "pending", "incomplete", "empty_marker", "populated", "unknown"]
    repeated_groups: int
    links: int
    frames: int
    open_roots: int
    scrollable: bool | None
    next_link: bool | None
    load_more: bool | None


def detect(items: list[AccessibleNode], evidence: dict) -> ListingSignals:
    rows = Counter(
        (item.parent, item.role)
        for item in items
        if item.role in {"article", "listitem", "row", "link"}
    )
    groups = sum(count > 1 for count in rows.values())
    if evidence["busy"]:
        state = "busy"
    elif evidence["incomplete"]:
        state = "incomplete"
    elif evidence["empty_marker"] and not evidence["populated"] and not groups:
        state = "empty_marker"
    elif evidence["pending"] and not evidence["populated"] and not groups:
        state = "pending"
    elif evidence["populated"] or groups:
        state = "populated"
    else:
        state = "unknown"
    return ListingSignals(
        state,
        groups,
        sum(item.link for item in items),
        evidence["frames"],
        evidence["open_roots"],
        evidence["scrollable"] or None,
        evidence["next_link"] or None,
        any(
            i.role == "button" and i.name.casefold().startswith(("load more", "show more"))
            for i in items
        )
        or None,
    )
