"""Classify trusted error codes only. Page text never authorizes another attempt."""

from browser_to_mcp.access.classification import classify as access_reason

HTTP_FALLBACK = {"invalid_json", "invalid_shape", "invalid_output", "timeout", "connection_refused"}


def classify(code: str) -> str:
    if code in {"listing_not_ready", "timeout", "connection_refused"}:
        return "loading"
    if code in {"listing_incomplete", "source_changed"}:
        return "stale_observation"
    if code in {"results_area", "unconfirmed_empty", "missing_field", "selector_timeout"}:
        return "changed_layout"
    if code in {"invalid_json", "invalid_shape", "invalid_output", "page_listing_response"}:
        return "malformed_response"
    if code in {"invalid_task", "invalid_proposal", "task_interaction", "input"}:
        return "unsupported_input"
    if code in {"restricted", "redirect", "blocked_destination", "task_login", "task_challenge"}:
        return "access_restricted"
    return "stop"


def can_reobserve(code, diagnostic):
    nav = diagnostic.navigation
    return (
        classify(code) in {"loading", "stale_observation", "changed_layout"}
        and not access_reason(nav, diagnostic.policy)
        and not nav.blocked_data
        and not nav.verification_request
    )
