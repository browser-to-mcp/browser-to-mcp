"""Loopback-only HTTP and browser catalogue. Expected answers are independent of the site."""

import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import yaml

from browser_to_mcp.browser.providers import local

EXPECTED = {
    "book-42": dict(title="The Green Notebook", price=12.5, stock_count=0, available=False),
    "book-43": dict(title="Coastal Maps", price=9.95, stock_count=7, available=True),
}
API = {
    "book-42": b'{"name":"The Green Notebook","cost":12.50,"qty":0,"inStock":false,'
    b'"ignored":"private-response-data"}',
    "book-43": b'{"name":"Coastal Maps","cost":9.95,"qty":7,"inStock":true}',
    "invalid": b'{"partial":',
    "empty": b'{"results":[]}',
    "login": b'<form><input type="password"></form>',
    "challenge": b'{"message":"Verify you are human"}',
    "slow": b'{"message":"rate_limit_exceeded"}',
    "stalled": b'{"status":403}',
    "api-error": b'{"ok":false}',
    "server-error": b'{"statusCode":503,"message":"private-response-data"}',
    "oversize": b"-" * 262145,
    "wrong": b'{"name":"Old","cost":"12.50","qty":0,"inStock":false}',
}
INCOMPLETE = b'{"name":"Old","qty":9000,"inStock":true}'
PAGES = {
    "book-43": b"<h1>Coastal Maps</h1><b>9.95</b><i>7</i><em>true</em>",
    "broken": b"<h1>Private</h1><b>private-response-data</b><i>1</i><em>true</em>",
}
GREEN = b"<h1>The Green Notebook</h1><b>12.5</b><i>0</i><em>false</em>"


class Books(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append((self.path, dict(self.headers)))
        item = self.path.split("/")[-1]
        api = self.path.startswith("/api/")
        if api:
            body = INCOMPLETE if self.server.incomplete else API.get(item, INCOMPLETE)
        else:
            body = PAGES.get(item, GREEN)
        status = int(item) if api and item.isdigit() else 200
        if not api and item == "browser-denied":
            status = 403
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "/api/book-42")
        self.send_header("Content-Type", "application/json" if api else "text/html")
        self.send_header("Set-Cookie", "private-response-data=hidden")
        if item != "oversize":
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if api and item == "stalled":
            self.wfile.write(body[:-1])
            self.connection.settimeout(2)
            self.rfile.read(1)  # Wait for the client to close the unfinished response.
            return
        self.wfile.write(body)

    def log_message(self, *_):
        pass


@contextmanager
def catalog():
    with ThreadingHTTPServer(("127.0.0.1", 0), Books) as site:
        site.requests = []
        site.incomplete = False
        thread = threading.Thread(
            target=site.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        try:
            yield site
        finally:
            site.shutdown()
            thread.join()


async def fixture_address(host, port):
    assert host == "catalog.example.org"
    return "127.0.0.1"


@contextmanager
def local_only():
    # The production resolver refuses loopback. Substitute only in this test process.
    with (
        patch("browser_to_mcp.http_lookup.client.resolve_address", fixture_address),
        patch(
            "browser_to_mcp.browser.providers.local.launch_chromium", wraps=local.launch_chromium
        ) as launches,
    ):
        yield launches


def contract(site):
    safety = dict(
        timeout_seconds=5, risk="read_only", retry="none", idempotency="safe", confirmation="never"
    )
    outputs = dict(title="string", price="number", stock_count="integer", available="boolean")
    selectors = dict(title="h1", price="b", stock_count="i", available="em")
    return dict(
        name="catalog_lookup",
        description="Read a fictional book",
        version=1,
        risk="read_only",
        manifest={"version": 1},
        permissions={"allowed_domains": ["127.0.0.1", "catalog.example.org"]},
        inputs={"item": {"type": "string", "min_length": 1}},
        http=dict(
            url=f"http://catalog.example.org:{site.server_port}/api/" + "{{item}}",
            fields=dict(title="name", price="cost", stock_count="qty", available="inStock"),
            timeout_seconds=2,
            total_timeout_seconds=15,
        ),
        steps=[
            dict(
                id="open",
                action="goto",
                **safety,
                url=f"http://127.0.0.1:{site.server_port}/books/" + "{{item}}",
            ),
            *(
                dict(id=name, action="extract_text", selector=selector, **safety)
                for name, selector in selectors.items()
            ),
        ],
        outputs={name: {"type": kind} for name, kind in outputs.items()},
        success=[
            dict(id="check_" + name, field=name, assertion="output_not_empty") for name in outputs
        ],
    )


def write(directory, raw):
    path = directory / "catalog.yaml"
    path.write_text(yaml.safe_dump(raw))
    return path


def check(actual, expected):
    assert actual == expected
    assert all(type(actual[k]) is type(v) for k, v in expected.items())


if __name__ == "__main__":
    from browser_to_mcp.cli import main

    with local_only():
        main()
