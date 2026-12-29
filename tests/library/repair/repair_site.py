"""Controlled listing, independent answers and real MCP sessions for repair tests."""

import asyncio
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from evaluation_site import candidate, write_candidate
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from browser_to_mcp.evaluation.service import digest, evaluate
from browser_to_mcp.library.store import Library
from browser_to_mcp.repair import service
from browser_to_mcp.tracing import WorkflowTrace

ORIGINAL = """<main id="results"><article class="product">
<a class="title" title="Notebook" href="/products/1">Notebook</a>
<b class="price">$4.50</b></article></main>"""
CHANGED = ORIGINAL.replace('class="price"', 'class="cost"')


@pytest.fixture(scope="module")
def shop():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.server.requests.append(self.path)
            body = self.server.page.encode()
            self.send_response(self.server.status)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.base = f"http://127.0.0.1:{server.server_port}"
        server.requests, server.page, server.status = [], ORIGINAL, 200
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(2)


def workflow(base, selector):
    data = candidate(base)
    data["inputs"] = {}
    data["permissions"]["static_only"] = True
    data["steps"][0].update(url=base + "/catalog", timeout_seconds=10)
    step = data["steps"][1]
    step["record"]["fields"]["price_text"]["selector"] = selector
    del step["paging"], data["outputs"]["collection"]
    return data


def expected(base):
    row = dict(title="Notebook", price_text="$4.50", product_url=base + "/products/1")
    return {"products": [row]}


def plan(base):
    return dict(
        name="One product",
        requirements_source="List each product, price and link in order",
        expectations_source="One notebook at the independently specified catalog price",
        mode="mixed",
        not_applicable={
            tag: "Fixed single page without inputs."
            for tag in ("invalid_input", "changed_inputs", "combined_filters", "multiple_pages")
        },
        cases=[
            dict(
                id="notebook",
                covers=["demonstration"],
                inputs={},
                expected=dict(outcome="outputs", outputs=expected(base)),
            ),
            dict(
                id="empty",
                covers=["zero_results"],
                inputs={},
                fixture_html='<main id="results"><p class="empty">No results</p></main>',
                expected=dict(outcome="outputs", outputs={"products": []}),
            ),
            dict(
                id="missing_link",
                covers=["changed_page"],
                inputs={},
                fixture_html=ORIGINAL.replace('href="/products/1"', ""),
                expected=dict(
                    outcome="error", category="assertion", path="outputs.products.0.product_url"
                ),
            ),
        ],
    )


def activate(library, review, **flags):
    return library.activate(
        review["tool"]["id"],
        review["version"]["version"],
        revision=review["tool"]["revision"],
        candidate_sha256=review["version"]["sha"],
        **flags,
    )


@pytest.fixture(scope="module")
def verified(tmp_path_factory, shop):
    root = tmp_path_factory.mktemp("original")
    base = shop.base
    source = write_candidate(root / "original.yaml", workflow(base, ".price"))
    suite = root / "original.json"
    suite.write_text(json.dumps(plan(base)))
    pin = digest(suite.read_bytes())
    directory = root / "original-evidence"
    report = asyncio.run(evaluate(source, suite, directory, pin))
    assert report.eligible, report.blockers
    return source, directory, pin


@pytest.fixture
def published(tmp_path, verified, shop):
    source, directory, pin = verified
    library = Library(tmp_path / "library")
    shop.page, shop.status = ORIGINAL, 200
    shop.requests.clear()
    draft = library.import_draft(source, origin="Original catalog")
    tested = library.attach_tests(draft["tool"]["id"], 1, directory, pin)
    return library, activate(library, tested, approve=True)


def call(library, review, base, *, broken=False):
    parameters = StdioServerParameters(
        command=sys.executable,
        args=[
            "-c",
            "from browser_to_mcp.cli import main; main()",
            "library",
            "--directory",
            str(library.directory),
            "server",
            "--trace-dir",
            str(library.directory / "traces"),
        ],
        env={k: os.environ[k] for k in ("PLAYWRIGHT_BROWSERS_PATH",) if k in os.environ},
    )

    async def invoke():
        async with stdio_client(parameters) as streams, ClientSession(*streams) as client:
            await client.initialize()
            return await client.call_tool("catalog_check", {})

    result = asyncio.run(invoke())
    data = result.structuredContent
    assert result.isError is broken, data
    path = Path(data["trace_path"])
    trace = WorkflowTrace.model_validate_json(path.read_bytes())
    assert (
        result.meta["publication"]
        == trace.metadata.publication
        == dict(
            tool_id=review["tool"]["id"],
            version=review["version"]["version"],
            candidate_sha256=review["version"]["sha"],
        )
    )
    assert trace.metadata.manifest_digest == review["version"]["manifest"]
    if broken:
        assert trace.error and trace.status == "failed"
        guidance = result.meta["diagnosis"]
        if (
            trace.error.path == "outputs.products.0.price_text"
            and trace.error.category == "assertion"
        ):
            assert guidance["category"] == "layout_change"
            assert guidance["repairable"] is True
            assert "repair inspect" in guidance["next"]
        else:
            assert not guidance["repairable"]
        assert str(path) not in json.dumps(guidance)
        assert not trace.outputs and "outputs" not in data
    else:
        assert trace.outputs == data["outputs"] == expected(base)
    return path


def propose(
    library, failure, base, markup, *, selector=".price, .cost", attempt_limit=2, max_seconds=90
):
    source = write_candidate(library.directory / "repair.yaml", workflow(base, selector))
    regression = source.with_suffix(".json")
    case = dict(
        id="renamed_price",
        covers=["changed_page"],
        inputs={},
        fixture_html=markup,
        expected=dict(outcome="outputs", outputs=expected(base)),
    )
    regression.write_text(json.dumps(case))
    return service.propose(
        library,
        failure,
        source,
        regression,
        revision=library.list()[0]["revision"],
        confirm=True,
        attempt_limit=attempt_limit,
        max_seconds=max_seconds,
    )


def check(library, draft, *, pin=None, approve=True):
    return asyncio.run(
        service.test_repair(
            library,
            draft["tool"]["id"],
            draft["version"]["version"],
            revision=draft["tool"]["revision"],
            plan_sha256=pin or draft["plan_sha256"],
            approved_plan=approve,
        )
    )
