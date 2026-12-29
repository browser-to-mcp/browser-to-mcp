"""Explain a saved read offline. A diagnosis never grants approval or starts a read."""

import re

from browser_to_mcp.access.classification import Reason
from browser_to_mcp.tracing import WorkflowTrace

_MESSAGES = {
    "invalid_input": "Check the supplied inputs against the saved tool.",
    "revoked": "The saved approval is no longer current. Review the active version.",
    "sign_in": "The site requires sign-in. Stop and use a permitted public page.",
    "denied": "The site or browser policy blocked the read. Stop and review access.",
    "temporary": "The site or browser did not respond normally. Check availability first.",
    "empty": "The site confirmed that this search returned no matches.",
    "success": "The read completed successfully.",
    "cancelled": "The read was cancelled. No result was verified.",
    "layout_change": (
        "The saved page rules could not read a required field or identify the results area. "
        "Confirm the layout change before proposing a repair."
    ),
    "unknown": "The result could not be verified. Review the original failure before proceeding.",
}


def _result(category):
    return {
        "category": category,
        "message": _MESSAGES[category],
        "repairable": category == "layout_change",
    }


def diagnose_error(category: str, path: str, message: str) -> dict:
    """A preflight or transport error alone cannot establish that a page changed."""
    if category == "input":
        return _result("invalid_input")
    if category == "assertion" and message.startswith(
        "Product link is outside its reviewed host or path, or contains a secret."
    ):
        return _result("denied")
    if category == "permission":
        if path == "permissions.read_profile" or message.startswith(
            "The selected version or approval is no longer available."
        ):
            return _result("revoked")
        if f"[{Reason.LOGIN}," in message:
            return _result("sign_in")
        return _result("denied")
    if category == "runtime":
        if "Collection was cancelled" in message:
            return _result("cancelled")
        if re.search(r"HTTP (?:response|status) 5[0-9]{2}\b", message) or any(
            reason in message
            for reason in (
                "timed out",
                "overall timeout",
                "total deadline",
                "A browser request could not complete.",
                "The page returned an unsuccessful response.",
            )
        ):
            return _result("temporary")
    return _result("unknown")


def _layout_failure(trace: WorkflowTrace, confirmed: bool) -> bool:
    # Use exact engine diagnostics. A selector timeout can also mean a slow page.
    error = trace.error
    if not error or trace.outputs or not trace.actions:
        return False
    # Missing fields may be detected after the extraction step has already completed.
    action = trace.actions[-1]
    if action.action != "extract_records" or action.status not in {"completed", "failed"}:
        return False
    prefix, _, path = error.path.partition(".")
    step, _, field = path.partition(".")
    report = trace.verification.get(step)
    if not (
        action.step_id == step
        and report
        and report.method == "playwright"
        and report.stage == "execution"
        and report.stop_reason == "failed"
        and report.evidence == "unknown"
        and not report.conflicts
        and report.returned == 0
        and report.request_satisfied is None
        and report.source_exhausted is None
    ):
        return False
    if error.category == "runtime":
        return bool(
            confirmed is True
            and error.path == f"steps.{action.step_id}"
            and action.status == "failed"
            and any(a.action == "goto" and a.status == "completed" for a in trace.actions[:-1])
            and re.fullmatch(
                r"Action 'extract_records' timed out after [1-9][0-9]* seconds[.]", error.message
            )
        )
    if error.category != "assertion" or prefix != "outputs":
        return False
    message = error.message.removesuffix(" Collection is incomplete.")
    if error.path == f"outputs.{step}":
        return message == "Record extraction failed: results_area."
    return bool(field) and message in {
        "A required record field is missing or blank.",
        "Record extraction failed: ambiguous_cell.",
        "Record extraction failed: text_separator.",
        "Record extraction failed: missing_token.",
    }


def diagnose(trace: WorkflowTrace, *, layout_confirmed: bool = False) -> dict:
    """Only offer review for a failed extraction backed by execution evidence."""
    reports = trace.verification
    if trace.error and trace.error.category in {"permission", "input"}:
        return diagnose_error(trace.error.category, trace.error.path, trace.error.message)
    if any(
        r.stop_reason == "blocked" or any(f.action == "blocked" for f in r.frames)
        for r in reports.values()
    ):
        return _result("denied")
    if any(r.stop_reason == "cancelled" for r in reports.values()):
        return _result("cancelled")
    if trace.status == "failed" and _layout_failure(trace, layout_confirmed):
        return _result("layout_change")
    if trace.error:
        return diagnose_error(trace.error.category, trace.error.path, trace.error.message)
    if trace.status == "completed" and reports:
        if all(
            r.stage == "execution"
            and r.request_satisfied
            and not r.conflicts
            and r.evidence not in {"preview_only", "unknown"}
            for r in reports.values()
        ):
            if all(
                r.evidence == "empty_marker" and r.returned == 0 and trace.outputs.get(key) == []
                for key, r in reports.items()
            ):
                return _result("empty")
            if all(r.returned > 0 for r in reports.values()):
                return _result("success")
    return _result("unknown")
