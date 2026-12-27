"""Use real local DOMs to verify that component paths stay bounded and read-only."""

import asyncio
from contextlib import asynccontextmanager

import pytest
from playwright.async_api import async_playwright
from pydantic import ValidationError
from record_site import contract

from browser_to_mcp.chromium import launch_chromium
from browser_to_mcp.models import RecordExtractionField, StructuredOutput, WorkflowStep
from browser_to_mcp.observation.dom import Document, StaleObservation, observation_script
from browser_to_mcp.observation.shadow_dom import component_path, snapshot_script
from browser_to_mcp.records import RecordExtractionError, extract_records


@asynccontextmanager
async def local_page():
    async with async_playwright() as pw:
        browser = await launch_chromium(pw, headless=True)
        try:
            yield await browser.new_page()
        finally:
            await browser.close()


def read(page, area="item-list >>> #results", rows=".product", selector=".label", **field_options):
    data = contract("https://example.com", allow_empty=True)
    step = data["steps"][-1]
    step["selector"] = area
    step["record"].update(
        rows=rows, unique_by="title", fields={"title": {"selector": selector, **field_options}}
    )
    output = data["outputs"]["products"]
    output["items"]["properties"] = {"title": {"type": "string"}}
    return extract_records(page, WorkflowStep(**step), StructuredOutput(**output))


@pytest.mark.parametrize(
    "selector",
    [
        ">>> a",
        "a >>>",
        "a >>> >>> b",
        "a >>> b;alert(1)",
        "a >>> () => 1",
        "a >>> :scope",
        "a >>> b, c",
        "x >>> [bad",
        "x >>> " * 9 + "span",
    ],
)
def test_invalid_hops_are_rejected_before_browser_use(selector):
    with pytest.raises(ValidationError):
        RecordExtractionField(selector=selector)


def test_attribute_values_are_not_hops():
    assert not component_path('[title="a >>> b"]')
    RecordExtractionField(selector=':scope >>> slot[name="cost"]')


def test_slotted_text_preserves_rendered_breaks_and_adjacent_inline_fragments():
    async def exercise():
        async with local_page() as page:
            await page.set_content("""<main>
              <job-card>Senior<br>Engineer</job-card>
              <job-card><div>New</div><div>York</div></job-card>
              <job-card>Staff<span style="display:block">Data</span>Analyst</job-card>
              <job-card><b>Type</b><em>Script</em></job-card>
              <job-card>Dev<br hidden><div hidden>Skip</div>Ops</job-card>
              <job-card><div style="display:inline">Full</div>stack</job-card>
              <job-card>Remote<br><br>India</job-card>
              <job-card></job-card>
            </main><script>
              for (const card of document.querySelectorAll('job-card')) {
                card.attachShadow({mode:'open'}).innerHTML =
                  '<div class="title"><slot>Sales<br>Lead</slot></div>';
              }
            </script>""")
            titles = await read(page, "main", "job-card", ":scope >>> .title")
            assert [row["title"] for row in titles] == [
                "Senior Engineer",
                "New York",
                "Staff Data Analyst",
                "TypeScript",
                "DevOps",
                "Fullstack",
                "Remote India",
                "Sales Lead",
            ]
            raw = await read(
                page, "main", "job-card", ":scope >>> slot", normalize_whitespace=False
            )
            assert [row["title"] for row in raw] == [
                "Senior\nEngineer",
                "New\nYork",
                "Staff\nData\nAnalyst",
                "TypeScript",
                "DevOps",
                "Fullstack",
                "Remote\n\nIndia",
                "Sales\nLead",
            ]

    asyncio.run(exercise())


def test_unavailable_component_cannot_be_confirmed_empty():
    async def exercise():
        async with local_page() as page:
            await page.set_content('<main><p class="empty">Nothing here</p></main>')
            with pytest.raises(RecordExtractionError, match="component_unavailable"):
                await read(page, "main", "item-list >>> .product")
            await page.set_content("""<item-list hidden></item-list><script>
                document.querySelector('item-list').attachShadow({mode:'open'}).innerHTML =
                  '<div id="results"><p class="empty">Nothing here</p></div>';
              </script>""")
            with pytest.raises(RecordExtractionError, match="component_unavailable"):
                await read(page)
            await page.evaluate("document.querySelector('item-list').hidden = false")
            assert await read(page) == []

    asyncio.run(exercise())


def test_slot_reassignment_invalidates_references_and_reorders_the_rows():
    async def exercise():
        async with local_page() as page:
            await page.set_content("""<form name="host"></form><item-list>
              <article slot="a" class="product"><b class="label">One</b></article>
              <article slot="b" class="product"><b class="label">Two</b></article>
              </item-list><script>
              const host = document.querySelector('item-list');
              const root = host.attachShadow({mode:'open'});
              function build() {
                root.innerHTML = '<section id="results"><slot name="b"></slot>' +
                  '<slot name="a"></slot><slot name="b"></slot></section>';
              }
              build();
            </script>""")
            document = Document()
            handle = await page.evaluate_handle(observation_script(), document.epoch)

            async def sample():
                return await handle.evaluate("capture => capture(false)")

            first = await sample()
            document.apply(first)
            assert document.apply(await sample())
            assert await read(page) == [{"title": "Two"}, {"title": "One"}]
            prior = list(document.references)
            await page.evaluate("build()")
            assert not document.apply(await sample())
            assert document.references[-2] != prior[-2]
            with pytest.raises(StaleObservation):
                document.apply(first)
            await page.evaluate("""() => {
              host.children[0].slot = 'b';
              host.children[1].slot = 'a';
            }""")
            assert await read(page) == [{"title": "One"}, {"title": "Two"}]
            await handle.dispose()

    asyncio.run(exercise())


def test_budget_stops_large_or_deep_components_before_returning_rows():
    async def exercise():
        async with local_page() as page:
            for count, nested in [(513, False), (9, True)]:
                await page.set_content("<main></main>")
                await page.evaluate(
                    """([count, nested]) => {
                  let parent = document.querySelector('main');
                  for (let i = 0; i < count; ++i) {
                    const child = document.createElement('item-list');
                    parent.append(child);
                    const shadow = child.attachShadow({mode:'open'});
                    if (nested) parent = shadow;
                  }
                }""",
                    [count, nested],
                )
                view = await page.evaluate(snapshot_script(), False)
                assert view["clipped"] and not view["nodes"]
            await page.set_content("""<item-list></item-list><script>
                document.querySelector('item-list').attachShadow({mode:'open'}).innerHTML =
                  '<div id="results">' + '<b></b>'.repeat(25001) + '</div>';
              </script>""")
            with pytest.raises(RecordExtractionError, match="component_limit"):
                await read(page)

    asyncio.run(exercise())


def test_cancel_waiting_for_component_rows_closes_page():
    async def exercise():
        async with local_page() as page:
            await page.set_content("""<item-list></item-list><script>
                document.querySelector('item-list').attachShadow({mode:'open'}).innerHTML =
                  '<section id="results"></section>';
              </script>""")
            pending = asyncio.create_task(read(page))
            await asyncio.sleep(0.05)
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            assert page.is_closed()

    asyncio.run(exercise())


def test_rows_can_arrive_after_host_upgrade():
    async def exercise():
        async with local_page() as page:
            await page.set_content("""<item-list></item-list><script>
              setTimeout(() => {
                const root = document.querySelector('item-list').attachShadow({mode:'open'});
                root.innerHTML = '<section id="results"></section>';
                setTimeout(() => {
                  root.querySelector('section').innerHTML =
                    '<article class="product"><span class="label">Slate</span></article>';
                }, 200);
              }, 100);
            </script>""")
            assert await read(page) == [{"title": "Slate"}]

    asyncio.run(exercise())
