"""Document-local deltas, capability hints and bounded fallback on invented pages."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import async_playwright

from browser_to_mcp.chromium import launch_chromium
from browser_to_mcp.jobs.models import JobError
from browser_to_mcp.observation.accessibility import describe
from browser_to_mcp.observation.dom import Document, StaleObservation, observation_script, observe


@pytest.mark.parametrize("root, row", [("ol", "li"), ('div role="feed"', "article")])
def test_ordered_deltas_and_loading_evidence(root, row):
    async def exercise():
        async with async_playwright() as pw:
            browser = await launch_chromium(pw, headless=True)
            page = await browser.new_page()
            await page.set_content(
                '<nav><a href="/about">About</a><a href="/home">Home</a></nav>'
                f'<{root} id="results" aria-busy="true"></{root.split()[0]}>'
                '<button aria-label="Load more"></button><iframe></iframe>'
                '<input value="NEVER-SEND"><textarea>NEVER-SEND</textarea>'
                '<script>/*NEVER-SEND*/</script><section style="height:200vh"></section>'
            )
            document = Document()
            handle = await page.evaluate_handle(observation_script(), document.epoch)

            async def read():
                return await handle.evaluate("capture => capture(false)")

            first = await read()
            assert not document.apply(first)
            assert "NEVER-SEND" not in json.dumps(document.nodes)
            assert document.signals.state == "busy"
            assert document.signals.frames == 1 and document.signals.scrollable
            assert document.signals.load_more
            await page.evaluate("document.querySelector('nav a').textContent = 'About us'")
            assert document.apply(await read())
            with pytest.raises(StaleObservation):
                document.apply(first)
            await page.evaluate("results.removeAttribute('aria-busy')")
            document.apply(await read())
            assert document.signals.state == "pending"
            await page.evaluate("""results.innerHTML = '<p class="empty">No entries</p>'""")
            document.apply(await read())
            assert document.signals.state == "empty_marker"

            await page.evaluate(
                """tag => {
                  results.replaceChildren();
                  for (const name of ['A', 'B', 'A']) {
                    const item = document.createElement(tag);
                    item.innerHTML = '<a href="/item">' + name + '</a>';
                    results.append(item);
                  }
                }""",
                row,
            )
            document.apply(await read())
            assert document.signals.state == "populated"
            assert document.signals.links == 3
            assert document.signals.repeated_groups == 1

            def rows():
                return [
                    (node.name, document.references[node.id])
                    for node in describe(document.nodes)
                    if node.link and node.name in {"A", "B"}
                ]

            a, b, duplicate = rows()
            assert a[0] == duplicate[0] and a[1] != duplicate[1]
            unchanged = await read()
            assert unchanged["changed"] == []
            assert document.apply(unchanged)
            await page.evaluate("results.prepend(results.lastChild); results.lastChild.remove()")
            assert not document.apply(await read())
            assert rows() == [duplicate, a]
            await page.evaluate(
                "results.firstChild.replaceWith(results.firstChild.cloneNode(true))"
            )
            assert not document.apply(await read())
            assert rows()[0][1] not in {a[1], b[1], duplicate[1]}
            assert rows()[1] == a
            await page.evaluate("results.firstChild.setAttribute('aria-setsize', '20')")
            assert not document.apply(await read())
            assert document.signals.state == "incomplete"
            await handle.dispose()
            await browser.close()

    asyncio.run(exercise())


def test_busy_without_progress_times_out_without_an_empty_result():
    async def exercise():
        async with async_playwright() as pw:
            browser = await launch_chromium(pw, headless=True)
            page = await browser.new_page()
            await page.set_content('<main aria-busy="true"><ul></ul></main>')
            with pytest.raises(JobError) as caught:
                await observe(
                    page,
                    SimpleNamespace(reads=None),
                    lambda: None,
                    inventory=False,
                    listing=True,
                    static=False,
                )
            assert caught.value.code == "listing_not_ready"
            await browser.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("cancel", [True, False])
def test_stale_refresh_is_bounded_and_cancellation_disposes_handle(cancel):
    async def exercise():
        page = SimpleNamespace(
            evaluate_handle=AsyncMock(), is_closed=lambda: False, wait_for_timeout=AsyncMock()
        )
        handle = page.evaluate_handle.return_value
        if cancel:
            handle.evaluate.side_effect = asyncio.CancelledError
        else:
            handle.evaluate.return_value = {"base": 4, "length": 1, "metadata": {}}
        with pytest.raises(asyncio.CancelledError if cancel else JobError) as caught:
            await observe(
                page,
                SimpleNamespace(reads=None),
                lambda: None,
                inventory=False,
                listing=True,
                static=False,
            )
        if not cancel:
            assert caught.value.code == "listing_incomplete"
        assert (
            handle.dispose.await_count == page.evaluate_handle.await_count == (1 if cancel else 2)
        )

    asyncio.run(exercise())


def test_handles_from_different_documents_cannot_share_deltas(catalog_site):
    site, base = catalog_site
    site.markup = "<ol><li>Same label</li></ol>"

    async def exercise():
        async with async_playwright() as pw:
            browser = await launch_chromium(pw, headless=True)
            page = await browser.new_page()
            await page.goto(base)
            before = Document()
            first = await page.evaluate_handle(observation_script(), before.epoch)
            before.apply(await first.evaluate("read => read(false)"))
            delayed = await first.evaluate("read => read(false)")
            await first.dispose()
            await page.reload()
            after = Document()
            second = await page.evaluate_handle(observation_script(), after.epoch)
            after.apply(await second.evaluate("read => read(false)"))
            assert before.nodes == after.nodes
            assert set(before.references).isdisjoint(after.references)
            assert delayed["base"] == after.revision
            with pytest.raises(StaleObservation):
                after.apply(delayed)
            assert after.apply(await second.evaluate("read => read(false)"))
            await second.dispose()
            await browser.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("transition", ["reload", "route", "rewrite"])
def test_navigation_refreshes_without_reusing_old_rows(catalog_site, monkeypatch, transition):
    site, base = catalog_site
    site.markup = "<main><article>Previous page</article></main>"
    replacement = "<main><article>New page</article></main>"

    async def exercise():
        async with async_playwright() as pw:
            browser = await launch_chromium(pw, headless=True)
            page = await browser.new_page()
            await page.goto(base)
            wait = page.wait_for_timeout
            changed = False

            async def between_samples(milliseconds):
                nonlocal changed
                if milliseconds == 150 and not changed:
                    changed = True
                    site.markup = replacement
                    if transition == "reload":
                        await page.reload()
                    elif transition == "route":
                        await page.evaluate(
                            """html => {
                          history.pushState({}, '', '/next');
                          document.body.innerHTML = html;
                        }""",
                            replacement,
                        )
                    else:
                        await page.set_content(replacement)
                else:
                    await wait(milliseconds)

            monkeypatch.setattr(page, "wait_for_timeout", between_samples)
            result = await observe(
                page,
                SimpleNamespace(reads=None, observed_resource_types=set(), blocked_resources=[]),
                lambda: None,
                inventory=False,
                listing=True,
                static=False,
            )
            assert changed and result["observation"]["retries"] == 1
            assert result["observation"]["revision"] == 2
            assert [node["text"] for node in result["nodes"] if node["text"]] == ["New page"]
            await browser.close()

    asyncio.run(exercise())
