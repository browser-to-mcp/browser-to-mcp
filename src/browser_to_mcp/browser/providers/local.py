"""Fresh headless Chromium, with the existing managed installer and sandbox checks."""

from dataclasses import dataclass

from browser_to_mcp.chromium import launch_chromium

from .base import Capabilities


@dataclass(frozen=True, slots=True)
class LocalChromium:
    install_missing: bool = False
    channel: str | None = None
    args: tuple[str, ...] = ()
    capabilities = Capabilities(environment="local", sandboxed=True, isolated=True)

    def preflight(self) -> None:
        pass

    async def launch(self, playwright):
        return await launch_chromium(
            playwright,
            headless=True,
            install_missing=self.install_missing,
            channel=self.channel,
            args=self.args,
        )
