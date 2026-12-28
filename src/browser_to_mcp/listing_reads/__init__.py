"""Resolve built-in and locally approved listings by exact page and content."""

from importlib.resources import files

from browser_to_mcp.knowledge.profiles import decode
from browser_to_mcp.knowledge.registry import local
from browser_to_mcp.models import Workflow

from .contracts import Profile, Read, canonical

__all__ = [
    "Profile",
    "Read",
    "canonical",
    "describe",
    "feed_notice",
    "lookup",
    "matches",
    "review",
    "start_session",
]

PROFILES = (decode(files("browser_to_mcp.knowledge").joinpath("micro1.json").read_bytes()),)
FEED_SCOPE = (
    "Checks cover only the returned titles in feed order. Coverage remains partial. "
    "A pass cannot establish screen order, a count of unique jobs or that every job was shown."
)


def lookup(page: str) -> Profile | None:
    if not isinstance(page, str):
        return None
    return local(page) or next((rule for rule in PROFILES if rule.page == page), None)


def matches(key: str, page: str) -> bool:
    try:
        profile = lookup(page)
    except ValueError:
        return False
    return bool(profile and profile.key == key)


def describe(key: str, page: str):
    rule = lookup(page)
    if not rule or rule.key != key:
        raise ValueError("Listing read profile changed.")
    return rule.summary()


def feed_notice(duplicates: str) -> str:
    """Describe the saved behavior, including manually authored duplicate rules."""
    titles = {
        "deduplicate": "Each title appears once, in feed order.",
        "keep": "Titles stay in feed order, including repeats.",
        "reject": "Titles stay in feed order. A repeated title stops the read.",
    }[duplicates]
    return (
        f"Site scripts stay off. {titles} "
        "Different jobs can share a title. The order on screen may differ."
    )


def review(workflow: Workflow) -> dict[str, object]:
    key = workflow.permissions.read_profile
    if not key:
        return {}
    fields: dict[str, object] = {"read_profile": describe(key, workflow.steps[0].url)}
    if workflow.permissions.feed_only:
        fields["feed_only"] = True
        fields["feed_notice"] = feed_notice(workflow.steps[-1].record.duplicates)
        fields["evaluation_scope"] = FEED_SCOPE
    return fields


def start_session(key, page, factory, batches):
    from .session import ListingSession

    if not key:
        return None
    profile = lookup(page)
    if profile is None or profile.key != key:
        raise ValueError("Listing read profile changed. Rebuild and review this workflow.")
    return ListingSession(profile, factory, batches=batches)
