"""Fail closed before either method can send an unreviewed request."""

import asyncio
import json
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from lookup_site import contract, write

from browser_to_mcp import load_workflow, replay
from browser_to_mcp.cli import run
from browser_to_mcp.http_lookup.client import LookupError, _decode, fetch_json
from browser_to_mcp.http_lookup.lookup import lookup
from browser_to_mcp.replay import WorkflowExecutionError, replay_workflow
from browser_to_mcp.structured_outputs import OutputValidationError
from browser_to_mcp.validation import WorkflowValidationError


@pytest.mark.parametrize(
    "change",
    [
        {"url": "https://unreviewed.example.org/{{item}}"},
        {"url": "https://{{item}}.catalog.example.org/"},
        {"url": "https://catalog.example.org/{{unknown}}"},
        {"url": "https://catalog.example.org/{{item}}?api_key=something"},
        {"url": "https://user:pw@catalog.example.org/{{item}}"},
        {"url": "http://127.0.0.1/{{item}}"},
        {"url": "https://catalog.example.org/#{{item}}"},
        {"url": "file:///{{item}}"},
        {"fields": {"title": "title"}},
        {"method": "POST"},
        {"headers": {"cookie": "session"}},
        {"timeout_seconds": 0},
        {"timeout_seconds": 15},
        {"timeout_seconds": True},
        {"total_timeout_seconds": 301},
    ],
)
def test_closed_review_contract(tmp_path, site, change):
    raw = contract(site)
    raw["http"].update(change)
    with pytest.raises(WorkflowValidationError):
        load_workflow(write(tmp_path, raw))


def test_dry_run_exposes_reviewed_contract(tmp_path, site, capsys):
    raw = contract(site)
    assert run(["dry-run", str(write(tmp_path, raw))]) == 0
    assert json.loads(capsys.readouterr().out)["http"] == raw["http"]
    raw["inputs"]["item"]["sensitive"] = True
    with pytest.raises(WorkflowValidationError):
        load_workflow(write(tmp_path, raw))


@pytest.mark.parametrize("inputs", [[], ["item="], ["item=.."], ["item=a", "url=bad"]])
def test_input_validation_precedes_requests(inputs, loaded, launches, site):
    with pytest.raises(WorkflowExecutionError) as failure:
        asyncio.run(replay_workflow(loaded, inputs))
    assert failure.value.category == "input"
    launches.assert_not_called()
    assert site.requests == []


def test_one_encoded_segment(loaded, launches, site):
    asyncio.run(replay_workflow(loaded, ["item=https://another.example.com/?a=b#c"]))
    assert site.requests[0][0] == "/api/https%3A%2F%2Fanother.example.com%2F%3Fa%3Db%23c"


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "169.254.169.254",
        "10.1.1.1",
        "192.168.1.1",
        "224.0.0.1",
        "::1",
        "fd00::1",
        "::ffff:127.0.0.1",
        "fe80::1",
        "ff02::1",
        "100.64.0.1",
    ],
)
def test_mixed_dns_answers_forbid_both_methods(loaded, address):
    async def attempt():
        answers = [(0, 0, 0, "", (ip, 80)) for ip in ("93.184.216.34", address)]
        with (
            patch.object(asyncio.get_running_loop(), "getaddrinfo", return_value=answers),
            patch.object(httpx.AsyncHTTPTransport, "handle_async_request") as get,
            patch.object(replay, "async_playwright") as browser,
        ):
            with pytest.raises(WorkflowExecutionError) as failure:
                await replay_workflow(loaded, ["item=book-42"])
            assert failure.value.category == "permission"
            assert failure.value.attempts[0].outcome == "blocked_destination"
            browser.assert_not_called()
            get.assert_not_called()

    asyncio.run(attempt())


def test_tls_identity_and_pinned_connection():
    async def attempt():
        answers = [(0, 0, 0, "", ("93.184.216.34", 443))]
        with (
            patch.object(asyncio.get_running_loop(), "getaddrinfo", return_value=answers) as dns,
            patch.object(
                httpx.AsyncHTTPTransport,
                "handle_async_request",
                side_effect=httpx.ConnectError("private network message"),
            ) as get,
        ):
            with pytest.raises(LookupError, match="HTTP request failed") as failure:
                await fetch_json(
                    "https://api.example.org/book?a=1", ["example.org"], timeout_seconds=2
                )
            assert not failure.value.recoverable
            assert "private" not in str(failure.value)
            dns.assert_awaited_once()
            get.assert_awaited_once()
            request = get.await_args.args[0]
            assert str(request.url) == "https://93.184.216.34/book?a=1"
            assert request.method == "GET"
            assert request.headers["host"] == "api.example.org"
            assert request.extensions["sni_hostname"] == "api.example.org"

    asyncio.run(attempt())


@pytest.mark.parametrize(
    "value", [b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":"\xff"}', b'{"a":"\\ud800"}', b"[]", b"null"]
)
def test_invalid_data_is_recoverable(value):
    with pytest.raises(LookupError) as failure:
        _decode(value)
    assert failure.value.recoverable


@pytest.mark.parametrize(
    "value",
    [
        b'{"error":"unrecognized"}',
        b'{"message":"sign_in_required"}',
        b'{"message":"\\u006cogin required"}',
        b'{"status":429}',
        b'{"error":"Access denied"',
        b"<!DOCTYPE html><title>Just a moment</title>",
    ],
)
def test_restrictions_and_api_failures_are_terminal(value):
    with pytest.raises(LookupError) as failure:
        _decode(value)
    assert not failure.value.recoverable


@pytest.mark.parametrize(
    "field,value",
    [
        ("qty", False),
        ("qty", "0"),
        ("qty", Decimal("1.0")),
        ("cost", True),
        ("cost", "12.50"),
        ("cost", Decimal("1e9999")),
        ("cost", Decimal("1.234567890123456789")),
        ("inStock", 0),
        ("inStock", "false"),
        ("name", None),
        ("name", 1),
        ("name", " "),
    ],
)
def test_typed_json_does_not_coerce_strings_or_bools(loaded, field, value):
    data = dict(name="Book", qty=0, cost=Decimal("12.50"), inStock=False)
    data[field] = value
    with (
        patch("browser_to_mcp.http_lookup.lookup.fetch_json", AsyncMock(return_value=data)),
        pytest.raises(OutputValidationError),
    ):
        asyncio.run(lookup(loaded.workflow, "https://catalog.example.org/"))


def test_valid_titles_do_not_look_like_access_errors():
    assert _decode(b'{"title":"The Challenge"}') == {"title": "The Challenge"}


@pytest.mark.parametrize(
    "headers,code",
    [
        ({"Retry-After": "30"}, "restricted"),
        ({"WWW-Authenticate": "Basic"}, "restricted"),
        ({"CF-Mitigated": "challenge"}, "restricted"),
        ({"Content-Type": "text/html"}, "restricted"),
        ({"Content-Length": "262145"}, "too_large"),
        ({"Content-Encoding": "gzip"}, "encoded"),
    ],
)
def test_stop_on_headers_before_reading_body(headers, code):
    from browser_to_mcp.http_lookup.client import _read

    with pytest.raises(LookupError) as error:
        asyncio.run(_read(httpx.Response(200, headers=headers), bytearray()))
    assert error.value.code == code
    assert not error.value.recoverable


@pytest.mark.parametrize(
    "value",
    [
        b'{"status":500}',
        b'{"statusCode":503}',
        b'{"status":"error"}',
        b'{"status":"FAILED"}',
        b'{"ok":false}',
    ],
)
def test_explicit_api_failure_in_a_200_response_is_terminal(value):
    with pytest.raises(LookupError) as error:
        _decode(value)
    assert error.value.code == "api_error"
    assert not error.value.recoverable


@pytest.mark.parametrize("field", ["ok", "success"])
def test_false_is_valid_for_a_reviewed_boolean(field):
    assert _decode(json.dumps({field: False}).encode(), [field]) == {field: False}
