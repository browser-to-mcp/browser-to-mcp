"""Prefer direct evidence about the main document over secondary policy errors."""

from enum import StrEnum

from .detection import Navigation


class Reason(StrEnum):
    DENIED = "access_denied"
    PROVIDER = "provider_denied"
    LOGIN = "sign_in_required"
    LIMITED = "rate_limited"
    VERIFY = "verification_required"
    DEPENDENCY = "blocked_dependency"
    REDIRECT = "redirect"
    UNKNOWN = "insufficient_evidence"


def classify(nav: Navigation, policy: str | None) -> Reason | None:
    if denial := nav.confirmed_denial:
        if denial.indication == "verification_required":
            return Reason.VERIFY
        if denial.indication == "provider_denied":
            return Reason.PROVIDER
    if nav.status == 403:
        return Reason.DENIED
    if nav.status == 401:
        return Reason.LOGIN
    if nav.status == 429:
        return Reason.LIMITED
    if policy == "redirect" and nav.status and 300 <= nav.status < 400:
        return Reason.REDIRECT
    if nav.verification:
        return Reason.VERIFY
    if nav.login:
        return Reason.LOGIN
    if nav.required:
        return Reason.DEPENDENCY
    if policy or (nav.status and nav.status >= 400):
        return Reason.UNKNOWN
    if nav.blocked_data and nav.listing and nav.listing.state in {"pending", "busy"}:
        # An unknown script is not proof that a listing needs it.
        return Reason.UNKNOWN
    return None
