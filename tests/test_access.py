"""Value-free diagnostics are scoped to a single navigation."""

from types import SimpleNamespace

import pytest

from browser_to_mcp.access.classification import Reason, classify
from browser_to_mcp.access.detection import Event, Navigation, safe_host
from browser_to_mcp.access.transport import record_denial
from browser_to_mcp.browser_policy import BrowserBoundary


@pytest.mark.parametrize("frame_first", [True, False])
def test_main_denial_wins_in_both_orders_without_replacing_latched_policy(frame_first):
    boundary = BrowserBoundary(["example.test"], frame_stage="preview")
    if frame_first:
        boundary.frames.record("unsupported")
    boundary._main_response(boundary.access, 403)
    if not frame_first:
        boundary.frames.record("unsupported")
    assert boundary.failure.code == ("frame" if frame_first else "http_error")
    assert boundary.frames.notices[-1].action == "blocked"
    message = boundary.diagnostic().explain(boundary.failure.message)
    assert message.startswith("The site denied access")
    assert "HTTP response 403" in message and "preview" in message
    assert "policy=" + boundary.failure.code in message


def test_old_navigation_cannot_override_current_document():
    boundary = BrowserBoundary(["example.test"], frame_stage="inspection")
    main = object()
    boundary.page = SimpleNamespace(main_frame=main)
    old = boundary.access
    previous = SimpleNamespace(is_navigation_request=lambda: True)
    current = SimpleNamespace(is_navigation_request=lambda: True)
    boundary.access = Navigation("example.test")
    boundary._document_request_id = id(current)
    boundary._main_response(boundary.access, 200)
    boundary._main_response(old, 403)
    boundary._listing_response(SimpleNamespace(frame=main, request=previous, status=429))
    old.dependency("https://example.test/PRIVATE", 401)
    assert boundary.failure is None
    assert boundary.access.status == 200
    assert classify(boundary.access, None) is None


def test_optional_assets_cannot_change_the_main_status_or_prove_a_challenge():
    nav = Navigation()
    nav.document(200)
    for _ in range(100):
        nav.events.append(Event("asset", 403))
        nav.blocked("script")
    assert len(nav.events) == 16
    assert classify(nav, None) is None
    assert classify(nav, "write_request") == Reason.UNKNOWN
    nav.dependency("https://assets.example.test/PRIVATE?token=PRIVATE", 403)
    assert classify(nav, "listing_response") == Reason.DEPENDENCY
    assert "PRIVATE" not in repr(nav)


def test_preflight_is_not_a_server_denial_or_login_wall():
    boundary = BrowserBoundary(["jobs.example"], frame_stage="inspection")
    boundary.access.document(200)
    boundary.access.authorization_preflight = True
    boundary.deny("write_request")
    message = boundary.diagnostic().explain(boundary.failure.message)
    assert "Authorization header" in message and "blocked its permission check" in message
    assert "sign-in" not in message
    boundary.access.document(403)
    assert "Authorization header" not in boundary.diagnostic().explain("Denied")


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://example.test:8443/PRIVATE?key=PRIVATE#PRIVATE", "example.test"),
        ("https://name:secret@example.test/", None),
        ("https://bad%0ahost.test/", None),
        ("https://[", None),
    ],
)
def test_host_only(url, expected):
    assert safe_host(url) == expected


@pytest.mark.parametrize("target", ["page", "feed"])
def test_challenge_requires_a_matching_403_on_the_same_document(target):
    nav = Navigation("example.test")
    record_denial(
        nav,
        {"cf-mitigated": "challenge", "set-cookie": "PRIVATE"},
        target=target,
        attempt=1,
        feed_only=True,
    )
    nav.document(200)
    assert classify(nav, None) is None
    nav.dependency("https://feed.example.test/PRIVATE", 403)
    assert classify(nav, None) == (Reason.VERIFY if target == "feed" else Reason.DEPENDENCY)
    nav.document(403)
    assert classify(nav, None) == (Reason.VERIFY if target == "page" else Reason.DENIED)
    nav.document(429)
    assert classify(nav, None) == Reason.LIMITED
    assert "PRIVATE" not in repr(nav) and "cf-mitigated" not in repr(nav)
