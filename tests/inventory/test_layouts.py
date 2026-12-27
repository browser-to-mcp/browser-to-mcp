"""Two layouts, one unchanged detail traversal and accounting implementation."""

import asyncio
import json
from pathlib import Path

import pytest

from browser_to_mcp.builder.contracts import check_task, make_candidate
from browser_to_mcp.compiler import compile_workflow
from browser_to_mcp.replay import WorkflowExecutionError, render_input_pairs, replay_workflow


@pytest.fixture
def catalog(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "release"))
    import inventory_site

    return inventory_site


def table_markup(html, path):
    """A table listing, a sidebar directory and definition lists on detail pages."""
    if path == "/":
        return html.replace("nav>", "aside>")
    if path.startswith("/categories/"):
        return (
            html.replace("<main>", "<table><tbody>")
            .replace("</main>", "</tbody></table>")
            .replace("<article>", "<tr><td>")
            .replace("</article>", "</td></tr>")
            .replace('<p class="extra', '</td><td class="extra')
            .replace("Stars</p>", "Stars")
        )
    return (
        html.replace("<body>", "<body><dl>")
        .replace("</body>", "</dl></body>")
        .replace('<div class="', '<dd data-key="')
        .replace("</div>", "</dd>")
    )


def plan(catalog, site, base, layout):
    proposal = catalog.proposal()
    if layout == "table":
        original = site.html
        site.html = lambda path: table_markup(original(path), path)
        inventory = proposal["inventory"]
        inventory.update(
            category_links="aside a", detail={key: f"dd[data-key={key}]" for key in catalog.DETAILS}
        )
        inventory["listing"].update(area="tbody", rows="tr", link="td a", rating="td.star")
    checked, _ = check_task(catalog.task(base))
    return make_candidate(checked, json.dumps(proposal))[0]


@pytest.mark.parametrize("layout", ["cards", "table"])
def test_reviewed_layout_controls_detail_lookup_filters_and_totals(catalog, layout):
    with catalog.serve() as (site, base):
        loaded = plan(catalog, site, base, layout)
        args = catalog.B | {"max_price": 30}
        compiled = compile_workflow(loaded)
        inputs = compiled.input_model(**args).model_dump()
        result = asyncio.run(replay_workflow(loaded, render_input_pairs(loaded.workflow, inputs)))
        expected = catalog.expected(base, "B")
        expected["filtered"] = expected["result"][:1]
        assert result.outputs == expected
        assert len(site.requests) == 13
        assert all(method == "GET" for method, _ in site.requests)


@pytest.mark.parametrize("layout", ["cards", "table"])
def test_invalid_rating_stops_before_any_product_request(catalog, layout):
    with catalog.serve() as (site, base):
        site.mode = "broken"
        loaded = plan(catalog, site, base, layout)
        with pytest.raises(WorkflowExecutionError):
            asyncio.run(replay_workflow(loaded, render_input_pairs(loaded.workflow, catalog.B)))
        assert len(site.requests) == 2
