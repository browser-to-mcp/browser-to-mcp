"""Bounded, document-local evidence. Never keep page text or request objects here."""

import asyncio
import re
from collections import deque
from dataclasses import dataclass, field
from importlib.resources import files
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError

from browser_to_mcp.capabilities.detection import ListingSignals

SIGNALS = files("browser_to_mcp.access").joinpath("signals.js").read_text("utf-8")
RESTRICTED = {401, 403, 429}


def safe_host(url: str) -> str | None:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if parsed.username is not None or parsed.password is not None:
            return None
        if len(host) <= 253 and re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*", host):
            return host
    except ValueError:
        pass
    return None


@dataclass(frozen=True, slots=True)
class Event:
    kind: str
    status: int | None = None
    host: str | None = None


@dataclass(slots=True)
class Navigation:
    """Replace on navigation. Late callbacks retain only the previous object."""

    host: str | None = None
    status: int | None = None
    events: deque[Event] = field(default_factory=lambda: deque(maxlen=16))
    verification: bool = False
    login: bool = False
    required: Event | None = None
    listing: ListingSignals | None = None
    blocked_data: bool = False
    authorization_preflight: bool = False
    verification_request: bool = False
    denial_detail: str | None = None

    def document(self, status: int):
        self.status = status
        kind = "redirect" if 300 <= status < 400 else "document"
        self.events.append(Event(kind, status, self.host))

    def dependency(self, url: str, status: int | None):
        self.required = Event("required", status, safe_host(url))
        self.events.append(self.required)

    def blocked(self, kind: str):
        self.blocked_data |= kind in {"script", "fetch", "xhr"}
        self.events.append(Event("blocked_" + kind))

    def refused_method(self, method: str, url: str):
        # Use a narrow path hint only alongside a visible prompt. No parameters,
        # URL, or request bytes survive the decision.
        if method != "POST":
            return
        self.events.append(Event("blocked_post"))
        path = urlsplit(url).path[:512]
        if re.search(r"(?:^|/)(?:captcha|challenge|human-verification)(?:/|$)", path, re.I):
            self.verification_request = True

    async def inspect(self, page) -> bool:
        """Return whether the access check completed without a challenge or login."""
        if not self.status or not 200 <= self.status < 300 or self.verification or self.login:
            return False
        try:
            async with asyncio.timeout(0.5):
                flags = await page.evaluate(SIGNALS)
        except (PlaywrightError, TimeoutError):
            return False
        if not isinstance(flags, dict):
            return False
        # Require independent signals. A blocked POST, a word or a script cannot
        # establish a challenge. Never echo strings returned by an untrusted page.
        heading = flags.get("verificationHeading") is True
        title = flags.get("verificationTitle") is True
        widget = flags.get("widget") is True
        self.verification |= (heading and (title or self.verification_request)) or (
            widget and (heading or title)
        )
        self.login |= flags.get("loginPrompt") is True and flags.get("password") is True
        if self.verification or self.login:
            self.events.append(Event("verification" if self.verification else "login"))
            return False
        return True
