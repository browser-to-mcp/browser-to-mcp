"""Provider contract and isolation checks. No external traffic."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from anyio import CancelScope
from playwright.async_api import Error as PlaywrightError

from browser_to_mcp.browser.manager import open_browser
from browser_to_mcp.browser.providers.base import Capabilities
from browser_to_mcp.browser_policy import BrowserBoundary
from browser_to_mcp.builder.provider import post_json
from browser_to_mcp.chromium import ChromiumLaunchError
from browser_to_mcp.jobs.models import JobError
from browser_to_mcp.runtime.usage import ReplayUsage, measure_usage


class FakeProvider:
    capabilities = Capabilities("local", sandboxed=True, isolated=True)

    def __init__(self):
        self.context = SimpleNamespace(close=AsyncMock())
        self.browser = SimpleNamespace(close=AsyncMock())
        self.boundary = Mock(create_context=AsyncMock(return_value=self.context))
        self.launch = AsyncMock(return_value=self.browser)
        self.preflight = Mock()
        self.driver = AsyncMock()
        self.factory = Mock(return_value=self.driver)

    def open(self, **kwargs):
        return open_browser(provider=self, playwright_factory=self.factory, **kwargs)

    def assert_closed(self):
        self.boundary.close.assert_called_once()
        self.context.close.assert_awaited_once()
        self.browser.close.assert_awaited_once()
        self.driver.__aexit__.assert_awaited_once()
        self.launch.assert_awaited_once()


@pytest.mark.parametrize(
    "capabilities",
    [
        Capabilities("hosted", True, True),
        Capabilities("local", False, True),
        Capabilities("local", True, False),
        Capabilities("local", True, True, requires_display=True),
    ],
)
def test_unsupported_provider_never_receives_a_call(capabilities):
    provider = FakeProvider()
    provider.capabilities = capabilities
    with pytest.raises(ValueError):
        asyncio.run(provider.open().__aenter__())
    provider.preflight.assert_not_called()
    provider.factory.assert_not_called()
    provider.launch.assert_not_called()


def test_usage_counts_attempts_only_in_their_own_replay():
    async def local():
        with measure_usage() as usage:
            async with FakeProvider().open():
                await barrier.wait()
        return usage

    async def rejected():
        hosted = FakeProvider()
        hosted.capabilities = Capabilities("hosted", True, True)
        transport = httpx.MockTransport(lambda _: httpx.Response(403))
        with measure_usage() as usage:
            await barrier.wait()
            with pytest.raises(ValueError, match="hosted execution is unavailable"):
                async with hosted.open():
                    pytest.fail("unexpected hosted launch")
            with pytest.raises(JobError):
                await asyncio.create_task(post_json("https://model.test", {}, transport=transport))
        hosted.launch.assert_not_called()
        return usage

    async def run():
        local_usage, rejected_usage = await asyncio.gather(local(), rejected())
        assert local_usage == ReplayUsage(
            local_browser_launches=1, hosted_browser_requests=0, model_requests=0
        )
        assert rejected_usage == ReplayUsage(
            local_browser_launches=0, hosted_browser_requests=1, model_requests=1
        )

    barrier = asyncio.Barrier(2)
    asyncio.run(run())


def test_missing_display_stops_before_startup(monkeypatch):
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    factory = Mock()
    with pytest.raises(ChromiumLaunchError) as error:
        asyncio.run(open_browser(interactive=True, playwright_factory=factory).__aenter__())
    assert error.value.code == "chromium_display"
    factory.assert_not_called()


def test_startup_deadline_releases_driver_and_does_not_retry():
    provider = FakeProvider()

    async def stall(_):
        await asyncio.Event().wait()

    async def exercise():
        provider.launch.side_effect = stall
        with pytest.raises(TimeoutError):
            async with provider.open(deadline=asyncio.get_running_loop().time() + 0.05):
                pytest.fail("unexpected launch")

    asyncio.run(exercise())
    provider.driver.__aexit__.assert_awaited_once()
    provider.launch.assert_awaited_once()
    provider.browser.close.assert_not_called()


@pytest.mark.parametrize("failure", [asyncio.CancelledError, ConnectionError, TimeoutError])
def test_crashed_transport_does_not_hide_client_failure(failure):
    provider = FakeProvider()
    provider.context.close.side_effect = PlaywrightError("transport closed")

    async def exercise():
        with pytest.raises(failure):
            async with provider.open() as session:
                await session.context(provider.boundary)
                with pytest.raises(RuntimeError):
                    await session.context(provider.boundary)
                raise failure()
        assert session.closed
        provider.assert_closed()

    asyncio.run(exercise())


def test_disconnect_during_close_waits_for_cleanup():
    provider = FakeProvider()

    async def exercise():
        closing, resume = asyncio.Event(), asyncio.Event()

        async def close():
            closing.set()
            await resume.wait()

        async def run():
            async with provider.open() as session:
                await session.context(provider.boundary)

        provider.context.close.side_effect = close
        task = asyncio.create_task(run())
        await asyncio.wait_for(closing.wait(), 1)
        task.cancel()
        resume.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        provider.assert_closed()

    asyncio.run(exercise())


def test_mcp_cancellation_waits_for_all_browser_resources():
    async def exercise():
        provider = FakeProvider()
        closed = []

        def close(name):
            async def finish(*args):
                await asyncio.sleep(0)
                closed.append(name)

            return finish

        provider.context.close.side_effect = close("context")
        provider.browser.close.side_effect = close("browser")
        provider.driver.__aexit__.side_effect = close("driver")
        with CancelScope() as scope:
            async with provider.open() as session:
                await session.context(provider.boundary)
                scope.cancel()
                await asyncio.sleep(0)
        assert scope.cancelled_caught
        assert closed == ["context", "browser", "driver"]
        provider.assert_closed()

    asyncio.run(exercise())


def test_simultaneous_sessions_have_private_storage_and_disposable_files():
    async def exercise():
        barrier = asyncio.Barrier(2)
        url = "https://listing.example.test/"

        async def run(label):
            async with open_browser() as session:
                boundary = BrowserBoundary(
                    ["listing.example.test"], evaluation_page=(url, "<p>Book</p>")
                )
                context = await session.context(boundary)
                page = await context.new_page()
                await page.goto(url)
                await context.add_cookies([{"name": "job", "value": label, "url": url}])
                await page.evaluate("v => localStorage.setItem('job', v)", label)
                await page.evaluate(
                    """async value => {
                    const root = await navigator.storage.getDirectory();
                    const file = await root.getFileHandle('job.txt', {create:true});
                    const stream = await file.createWritable();
                    await stream.write(value);
                    await stream.close();
                }""",
                    label,
                )
                await barrier.wait()
                assert (
                    await page.evaluate("""async () => {
                    const root = await navigator.storage.getDirectory();
                    const handle = await root.getFileHandle('job.txt');
                    return (await handle.getFile()).text();
                }""")
                    == label
                )
                assert [c["value"] for c in await context.cookies()] == [label]
                assert await page.evaluate("localStorage.getItem('job')") == label
                assert not boundary.failure
            assert page.is_closed()

        await asyncio.wait_for(asyncio.gather(run("one"), run("two")), 15)

    asyncio.run(exercise())
