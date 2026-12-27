"""One inspection owns one document handle. Only changed nodes cross the browser pipe."""

from __future__ import annotations

import json
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from importlib.resources import files
from time import monotonic
from uuid import uuid4

from playwright.async_api import Error as PlaywrightError

from browser_to_mcp.capabilities.detection import ListingSignals, detect
from browser_to_mcp.capabilities.pagination import detect_paging
from browser_to_mcp.capabilities.readiness import ready_to_plan
from browser_to_mcp.jobs.models import JobError
from browser_to_mcp.observation.accessibility import describe
from browser_to_mcp.observation.shadow_dom import with_components

MAX_BYTES = 65536


class StaleObservation(ValueError):
    """A patch could not be applied unambiguously to the previous revision."""


def _listing_nodes(nodes):
    """Ignore unrelated navigation links and clocks when checking progress."""
    peripheral = set()
    for node in nodes:
        if node["tag"] in {"header", "footer", "aside", "nav"} or node["parent"] in peripheral:
            peripheral.add(node["id"])
        else:
            yield node


@dataclass
class Document:
    epoch: str = field(default_factory=lambda: uuid4().hex)
    revision: int = 0
    nodes: list[dict] = field(default_factory=list)
    references: list[tuple[str, int | str]] = field(default_factory=list)
    signals: ListingSignals | None = None
    sampled_groups: list[dict] = field(default_factory=list)

    def apply(self, delta: dict) -> bool:
        if delta.get("epoch") != self.epoch:
            raise StaleObservation
        size = delta["length"]
        if delta["base"] != self.revision or not 0 <= size <= 600:
            raise StaleObservation
        nodes = self.nodes[:size]
        refs = self.references[:size]
        changed = set()
        for identity, node in delta["changed"]:
            ref = (self.epoch, identity)
            index = node["id"]
            if index in changed or not 0 <= index <= len(nodes) or index >= size:
                raise StaleObservation
            changed.add(index)
            if index == len(nodes):
                nodes.append(node)
                refs.append(ref)
            else:
                nodes[index], refs[index] = node, ref
        if len(set(refs)) != size or len(nodes) != size:
            raise StaleObservation

        relevant = list(_listing_nodes(nodes))
        signals = detect(describe(relevant), delta["metadata"]["evidence"])
        groups = delta["metadata"].get("sampled_groups", [])
        stable = (
            not any(node["id"] in changed for node in relevant)
            and size == len(self.nodes)
            and self.signals == signals
            and self.sampled_groups == groups
        )
        self.sampled_groups = groups
        self.nodes, self.references, self.signals = nodes, refs, signals
        self.revision += 1
        return stable


def observation_script(frames=None):
    package = files("browser_to_mcp.builder")
    capture = package.joinpath("snapshot.js").read_text("utf-8")
    changes = package.joinpath("listing_state.js").read_text("utf-8")
    if frames:
        capture = frames.guard_observation(capture)
    return f"epoch => ({changes})({with_components(capture)}, epoch)"


async def observe(page, boundary, check_boundary, *, inventory, listing, static, frames=None):
    started = monotonic()
    reader = frames.reader if frames else None
    # A reviewed traversal verifies all embeddings again, including unrelated ones.
    script = observation_script(None if reader else frames)
    # Keep one bounded read for static previews and inventory samples. A listing
    # receives a second sample within the original half-second startup window.
    dynamic = listing and not static
    await page.wait_for_timeout(350 if dynamic else 500)
    reads = boundary.reads
    deadline = started + (11.5 if reads else 3.5)
    handle = None
    document = Document()
    retries = 0
    try:
        while True:
            check_boundary()
            try:
                if handle is None:
                    handle = await page.evaluate_handle(script, document.epoch)
                delta = await handle.evaluate("(read, inventory) => read(inventory)", inventory)
                check_boundary()
                if delta.get("stale"):
                    raise StaleObservation
                if frames and not reader:
                    embeddings = delta["metadata"].pop("embeddings")
                    # The next bounded sample may see the final src or a detached
                    # widget. Preserve the revision chain even for an inert blank.
                    if document.revision or not frames.settling(embeddings):
                        frames.check(embeddings)
                if delta["metadata"].get("clipped"):
                    raise JobError("page_too_large")
                stable = document.apply(delta)
                if hasattr(boundary, "access"):
                    boundary.access.listing = document.signals
            except (StaleObservation, PlaywrightError) as error:
                check_boundary()
                if isinstance(error, PlaywrightError) and not any(
                    text in str(error).lower()
                    for text in ("execution context was destroyed", "cannot find context")
                ):
                    raise
                if retries or page.is_closed() or monotonic() >= deadline:
                    raise JobError("listing_incomplete") from None
                if handle:
                    with suppress(PlaywrightError):
                        await handle.dispose()
                handle, document = None, Document()
                retries += 1
                continue

            if (
                not listing
                or (reader and stable and document.signals.state != "busy")
                or (
                    static
                    and document.signals.state == "pending"
                    and boundary.initial_list
                    and await boundary.initial_list.visible_group(page)
                )
                or ready_to_plan(
                    document.signals,
                    stable=static or stable,
                    network_pending=bool(reads and (not reads.pages or reads.pending)),
                )
            ):
                break
            if static or monotonic() >= deadline:
                raise JobError("task_missing_data" if static else "listing_not_ready")
            await page.wait_for_timeout(150 if document.revision == 1 else 200)
    finally:
        if handle is not None:
            with suppress(PlaywrightError):
                await handle.dispose()

    metadata = delta["metadata"]
    metadata.pop("evidence")
    result = dict(metadata, nodes=document.nodes)
    report = dict(
        revision=document.revision,
        retries=retries,
        elapsed_ms=round((monotonic() - started) * 1000),
        signals=asdict(document.signals),
        resource_types=sorted(boundary.observed_resource_types),
        blocked_types=sorted({r.resource_type for r in boundary.blocked_resources}),
    )
    if reader:
        result["frame_documents"] = await reader.inspect(page)
    if listing and not static:
        hints = detect_paging(document.nodes, scrollable=bool(document.signals.scrollable))
        if hints:
            report["pagination"] = hints
    result["observation"] = report
    # Refuse an oversized view even if the browser's estimate was wrong.
    if len(json.dumps(result, ensure_ascii=False).encode()) > MAX_BYTES:
        raise JobError("page_too_large")
    return result
