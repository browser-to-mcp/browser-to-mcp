"""Only the engine chooses a provider. A provider cannot grant website access."""

from dataclasses import dataclass
from typing import Protocol

from playwright.async_api import Browser, Playwright


@dataclass(frozen=True, slots=True)
class Capabilities:
    environment: str
    sandboxed: bool
    isolated: bool
    requires_display: bool = False


class Provider(Protocol):
    capabilities: Capabilities

    def preflight(self) -> None: ...

    async def launch(self, playwright: Playwright) -> Browser: ...
