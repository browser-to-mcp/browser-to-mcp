"""Bounded listing readiness during discovery, before a selector has been reviewed."""

from .detection import ListingSignals


def ready_to_plan(signals: ListingSignals, *, stable: bool, network_pending: bool) -> bool:
    # A missing signal is not an empty result. Let the builder inspect unfamiliar
    # markup, but never treat this heuristic as verification of the returned rows.
    return stable and not network_pending and signals.state not in {"pending", "busy"}


def pending_fields(rows: list[dict], required: set[str]) -> bool:
    """Only retry missing values, never ambiguous cells or policy violations."""
    return any(
        row[key] is None or isinstance(row[key], str) and not row[key].strip()
        for row in rows
        for key in required
    )
