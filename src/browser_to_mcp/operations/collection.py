"""Validate continuity and accumulate qualifying identities across bounded snapshots."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from time import monotonic

from playwright.async_api import Page

from browser_to_mcp.browser_policy import BrowserBoundary
from browser_to_mcp.models import (
    MAX_LISTING_SCAN_ROWS,
    OutputValue,
    RecordValue,
    Workflow,
    WorkflowStep,
)
from browser_to_mcp.structured_outputs import OutputValidationError, RecordConflict
from browser_to_mcp.tracing import TracePage


@contextmanager
def observe_visit(evidence, records, number=1, index=None, parent=None):
    start = monotonic()
    event = TracePage(
        parent_index=parent,
        page_number=number,
        row_index=index,
        rows_read=0,
        records_collected=0,
        outcome="failed",
        duration_seconds=0,
    )
    try:
        yield event
    except asyncio.CancelledError:
        event.outcome = "cancelled"
        raise
    finally:
        event.records_collected = len(records)
        event.duration_seconds = monotonic() - start
        if evidence is not None:
            evidence.append(event)


async def visit_details(
    page: Page,
    workflow: Workflow,
    boundary: BrowserBoundary,
    check: Callable[[], None],
    evidence: list[TracePage],
    categories: list[RecordValue],
    inputs: dict[str, object],
) -> dict[str, OutputValue]:
    """One traversal owns action, item and page limits across all reviewed categories."""
    from browser_to_mcp.inventory.traversal import Traversal

    traversal = Traversal(page, workflow, boundary, check, evidence, categories)
    return await traversal.run(inputs)


class CollectionFailure(OutputValidationError):
    def __init__(self, step: WorkflowStep, reason: str, message: str):
        self.reason = reason
        super().__init__(f"steps.{step.id}.paging", message)


def fingerprint(value: object) -> bytes:
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)
    return sha256(data.encode()).digest()


@dataclass
class Collection:
    step: WorkflowStep
    previous: list[bytes] = field(default_factory=list)
    positions: list[int] = field(default_factory=list)
    seen: dict[bytes, bytes] = field(default_factory=dict)
    windows: set[bytes] = field(default_factory=set)
    inspected: int = 0
    matched: int = 0
    total: int | None = None

    def _overlap(self, current: list[bytes], positions: list[int]) -> int:
        if positions:
            start = positions[0]
            if (
                type(start) is not int
                or start < 1
                or any(type(p) is not int or p != start + i for i, p in enumerate(positions))
                or len(positions) != len(current)
                or (not self.previous and start != 1)
            ):
                self.changed()
        if not self.previous:
            return 0
        if bool(positions) != bool(self.positions):
            self.changed()
        if positions:
            shift = positions[0] - self.positions[0]
            if shift < 0 or shift > len(self.previous):
                self.changed()
            overlap = len(self.previous) - shift
            if (shift and overlap == len(current)) or self.previous[shift:] != current[:overlap]:
                self.changed()
            return overlap
        # Without positions only a shared ordered boundary proves adjacency.
        for length in range(min(len(self.previous), len(current)), 0, -1):
            if self.previous[-length:] == current[:length]:
                if length == len(current) and current != self.previous:
                    self.changed()
                # A displaced prefix returning behind the overlap could be a re-sort.
                # Without absolute positions we cannot distinguish it from new rows.
                displaced = set(self.previous[:-length])
                if displaced.intersection(current[length:]):
                    self.changed()
                return length
        self.changed()

    def changed(self):
        raise CollectionFailure(
            self.step, "source_changed", "Earlier rows changed, disappeared or skipped a position."
        )

    def consume(self, rows: list[RecordValue], navigation: dict) -> list[RecordValue]:
        paging = self.step.paging
        identities = [fingerprint(row) for row in rows]
        positions = navigation.get("positions", [])
        overlap = 0
        if paging.mode:
            for row, identity in zip(rows, identities, strict=True):
                old = self.seen.get(fingerprint(row[self.step.record.unique_by]))
                if old and old != identity and all(rule.matches(row) for rule in paging.filters):
                    raise RecordConflict(
                        f"steps.{self.step.id}.paging",
                        "The same record identity has conflicting values.",
                    )
            overlap = self._overlap(identities, positions)
            total = navigation.get("total")
            if self.previous and self.total != total:
                self.changed()
            self.total = total
            if total is not None and (
                total < self.inspected + len(rows) - overlap
                or (navigation["end"] and total != self.inspected + len(rows) - overlap)
            ):
                self.changed()
        signature = sha256(b"".join(sorted(identities))).digest()
        end_only = paging.mode and navigation["end"] and self.previous == identities
        if signature in self.windows and not end_only:
            raise CollectionFailure(
                self.step, "stalled", "A previously read result page appeared again."
            )
        self.windows.add(signature)
        self.inspected += len(rows) - overlap
        if paging.mode and self.inspected > MAX_LISTING_SCAN_ROWS:
            raise CollectionFailure(self.step, "record_limit", "Listing scan limit exceeded.")
        self.previous, self.positions = identities, positions
        additions = []
        for index in range(overlap, len(rows)):
            row = rows[index]
            if not all(rule.matches(row) for rule in paging.filters):
                continue
            self.matched += 1
            key = fingerprint(row[self.step.record.unique_by])
            if key in self.seen:
                if self.seen[key] != identities[index]:
                    raise RecordConflict(
                        f"steps.{self.step.id}.paging",
                        "The same record identity has conflicting values.",
                    )
                continue
            self.seen[key] = identities[index]
            additions.append(row)
        if not additions and not navigation["end"] and not paging.filters and paging.mode:
            raise CollectionFailure(
                self.step, "stalled", "The listing did not add any new records."
            )
        return additions
