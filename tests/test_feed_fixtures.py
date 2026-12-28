"""Offline feed replays must use the reviewed parser and never start a live read."""

import asyncio
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from playwright.async_api import APIRequest, Browser, Route

from browser_to_mcp import browser_policy, listing_reads, replay
from browser_to_mcp.jobs.candidate import check_candidate
from browser_to_mcp.listing_reads import Profile, Read

PAGE = "<main>PRIVATE</main><script>document.body.innerHTML='<input type=password>'</script>"
FEED = (
    b'{"roles":[{"job":" Team  Lead "},{"job":"Designer"},{"job":"Team Lead"}],"notes":"PRIVATE"}'
)


@pytest.fixture
def candidate(monkeypatch):
    def load(*, feed_only=True, host="feed"):
        profile = Profile(
            "board",
            "https://jobs.example.test/board",
            (Read(f"https://{host}.example.test/jobs", "fetch"),),
            ("roles",),
            "job",
            3,
            ":scope",
        )
        monkeypatch.setattr(listing_reads, "PROFILES", (profile,))
        step = dict(
            risk="read_only",
            idempotency="safe",
            confirmation="never",
            timeout_seconds=10,
            retry="none",
        )
        raw = dict(
            name="read_titles",
            description="Read distinct titles in feed order",
            version=1,
            manifest={"version": 1},
            risk="read_only",
            permissions=dict(
                allowed_domains=["jobs.example.test"], read_profile=profile.key, feed_only=feed_only
            ),
            inputs={},
            steps=[
                dict(step, id="open", action="goto", url=profile.page),
                dict(
                    step,
                    id="titles",
                    action="extract_records",
                    selector="main",
                    record=dict(
                        rows="article",
                        fields={"title": {"selector": ":scope"}},
                        unique_by="title",
                        duplicates="deduplicate",
                    ),
                ),
            ],
            outputs=dict(
                titles=dict(
                    type="array",
                    items=dict(type="object", properties={"title": {"type": "string"}}),
                    max_items=3,
                )
            ),
            success=[dict(id="checked", assertion="output_not_empty", field="titles")],
        )
        return check_candidate(json.dumps(raw))[0]

    return load


@pytest.fixture
def offline(monkeypatch):
    network = Mock(side_effect=AssertionError("Unexpected live access"))
    monkeypatch.setattr(APIRequest, "new_context", network)
    monkeypatch.setattr(Route, "fetch", network)
    monkeypatch.setattr(Route, "continue_", network)
    monkeypatch.setattr(browser_policy, "NativeListing", network)
    create = Browser.new_context

    async def check(browser, **kwargs):
        assert kwargs["offline"] and not kwargs["java_script_enabled"]
        assert kwargs["service_workers"] == "block"
        return await create(browser, **kwargs)

    monkeypatch.setattr(Browser, "new_context", check)
    yield
    network.assert_not_called()


@pytest.mark.parametrize("host", ["jobs", "feed"])
def test_offline_read_preserves_feed_order_and_records_both_inputs(
    candidate, offline, tmp_path, host
):
    result = asyncio.run(
        replay.replay_workflow(
            candidate(host=host), [], tmp_path, evaluation_html=PAGE, evaluation_feed=FEED
        )
    )
    assert result.outputs == {"titles": [{"title": "Team Lead"}, {"title": "Designer"}]}
    assert result.verification["titles"].evidence == "feed_order"
    raw = Path(result.trace_path).read_text()
    assert "PRIVATE" not in raw
    metadata = json.loads(raw)["metadata"]
    assert metadata["feed_transport"] == "fixture"
    assert metadata["evaluation_fixture_sha256"] == replay.evaluation_fixture_digest(PAGE, FEED)


def test_fixture_digest_is_unambiguous_and_preserves_html_hashes():
    digest = replay.evaluation_fixture_digest
    assert digest(None, None) is None
    assert digest(PAGE, None) == "sha256:" + hashlib.sha256(PAGE.encode()).hexdigest()
    digests = {
        digest(PAGE, FEED),
        digest(PAGE + " ", FEED),
        digest(PAGE, b" " + FEED),
        digest(PAGE + FEED.decode(), None),
    }
    assert len(digests) == 4


@pytest.mark.parametrize("case", ["missing_page", "missing_feed", "too_large", "wrong_mode"])
def test_invalid_fixture_rejected_before_browser_start(candidate, monkeypatch, case):
    start = Mock()
    monkeypatch.setattr(replay, "open_browser", start)
    feed = b"x" * (replay.MAX_FEED_BYTES + 1) if case == "too_large" else FEED
    with pytest.raises(replay.WorkflowExecutionError) as exc:
        asyncio.run(
            replay.replay_workflow(
                candidate(feed_only=case != "wrong_mode"),
                [],
                evaluation_html=None if case == "missing_page" else PAGE,
                evaluation_feed=None if case == "missing_feed" else feed,
            )
        )
    assert exc.value.category == "input"
    start.assert_not_called()


@pytest.mark.parametrize(
    "feed",
    [
        b'{"roles":[{"job":"PRIVATE"},{}]}',
        b'{"roles":[{"job":"PRIVATE","job":"different"}]}',
        b'{"roles":[' + b'{"job":"PRIVATE"},' * 3 + b'{"job":"over limit"}]}',
    ],
)
def test_reject_invalid_batches_without_partial_output(candidate, offline, tmp_path, feed):
    with pytest.raises(replay.WorkflowExecutionError) as exc:
        asyncio.run(
            replay.replay_workflow(
                candidate(), [], tmp_path, evaluation_html=PAGE, evaluation_feed=feed
            )
        )
    assert exc.value.category == "permission"
    assert exc.value.path == "steps.titles"
    raw = Path(exc.value.trace_path).read_text()
    assert not json.loads(raw)["outputs"]
    assert "PRIVATE" not in raw


def test_blocked_fixture_stops_before_feed_parse(candidate, offline, monkeypatch, tmp_path):
    parse = Mock(side_effect=AssertionError("Unexpected feed parse"))
    monkeypatch.setattr(Profile, "batch", parse)
    with pytest.raises(replay.WorkflowExecutionError) as exc:
        asyncio.run(
            replay.replay_workflow(
                candidate(),
                [],
                tmp_path,
                evaluation_html="<input type=password>",
                evaluation_feed=FEED,
            )
        )
    assert exc.value.category == "permission"
    assert (
        json.loads(Path(exc.value.trace_path).read_text())["metadata"]["feed_transport"]
        == "fixture"
    )
    parse.assert_not_called()


def test_approval_revoked_during_parse_prevents_release(candidate, offline, monkeypatch, tmp_path):
    parse = Profile.batch

    def revoke(profile, data, offset):
        rows = parse(profile, data, offset)
        monkeypatch.setattr(listing_reads, "PROFILES", ())
        return rows

    monkeypatch.setattr(Profile, "batch", revoke)
    with pytest.raises(replay.WorkflowExecutionError) as exc:
        asyncio.run(
            replay.replay_workflow(
                candidate(), [], tmp_path, evaluation_html=PAGE, evaluation_feed=FEED
            )
        )
    assert exc.value.category == "permission"
    assert exc.value.path == "steps.titles"
    assert not json.loads(Path(exc.value.trace_path).read_text())["outputs"]
