"""Resolve built-in and locally approved listings by exact page and content."""

from importlib.resources import files

from browser_to_mcp.knowledge.profiles import decode
from browser_to_mcp.knowledge.registry import local

from .contracts import Profile, Read, canonical

__all__ = ["Profile", "Read", "canonical", "describe", "lookup", "matches", "start_session"]

PROFILES = (decode(files("browser_to_mcp.knowledge").joinpath("micro1.json").read_bytes()),)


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


def start_session(key, page, factory, batches):
    from .session import ListingSession

    if not key:
        return None
    profile = lookup(page)
    if profile is None or profile.key != key:
        raise ValueError("Listing read profile changed. Rebuild and review this workflow.")
    return ListingSession(profile, factory, batches=batches)
