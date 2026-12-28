"""Only the task may request a fixed, script-free title feed."""

import json
from dataclasses import replace

import pytest

from browser_to_mcp import listing_reads
from browser_to_mcp.builder.contracts import check_task, make_candidate
from browser_to_mcp.jobs.models import JobError, Retrieval
from browser_to_mcp.jobs.retrieval import prepare_listing

PAGE = "https://jobs.example.test/board"
GET = listing_reads.Read("https://feed.example.test/jobs", "fetch")
PROFILE = listing_reads.Profile("jobs", PAGE, (GET,), ("jobs",), "title", 100, ".heading")
TASK = dict(
    name="list_titles",
    description="Read distinct titles",
    start_url=PAGE,
    allowed_domains=["jobs.example.test"],
    inputs={},
    fields={"title": {"description": "Listing title"}},
    shape="array",
)


@pytest.fixture(autouse=True)
def approved(monkeypatch):
    monkeypatch.setattr(listing_reads, "PROFILES", (PROFILE,))


def test_feed_only_requires_a_choice_and_pins_the_same_profile_after_reload():
    ordinary, original = check_task(TASK, automatic=True)
    assert ordinary.read_profile == PROFILE.key
    assert not ordinary.feed_only and b"feed_only" not in original
    assert check_task(TASK | {"feed_only": False}, automatic=True)[1] == original
    task, receipt = check_task(TASK | {"feed_only": True}, automatic=True)
    assert task.unique_by == "title" and task.read_profile == PROFILE.key
    reloaded, _ = check_task(json.loads(receipt))
    draft, data = make_candidate(reloaded)
    assert data == make_candidate(task)[1]
    assert draft.workflow.permissions.feed_only
    assert draft.workflow.permissions.read_profile == PROFILE.key
    assert draft.workflow.steps[-1].record.fields["title"].normalize_whitespace
    assert GET.url.encode() not in data


@pytest.mark.parametrize(
    "change",
    [
        {"start_url": PAGE + "?other=1"},
        {"read_profile": "stale"},
        {"allowed_domains": ["jobs.example.test", "feed.example.test"]},
        {
            "resource_hosts": [
                {
                    "host": "cdn.example.test",
                    "resource_type": "script",
                    "script_url_sha256": "a" * 64,
                }
            ]
        },
        {"inputs": {"query": {"description": "Search"}}},
        {"shape": "object"},
        {"max_pages": 2},
        {"allow_empty": True},
        {"fields": TASK["fields"] | {"salary": {"description": "Salary"}}},
        {"fields": {"title": {"description": "Title", "type": "integer"}}},
        {"fields": {"title": {"description": "Link", "link_path_prefix": "/jobs/"}}},
    ],
)
def test_feed_task_rejects_wider_access_or_other_outputs(change):
    with pytest.raises(JobError) as error:
        check_task(TASK | {"feed_only": True} | change, automatic=True)
    assert error.value.code == "invalid_feed_task"


def test_choice_must_be_a_boolean():
    with pytest.raises(JobError) as error:
        check_task(TASK | {"feed_only": "true"}, automatic=True)
    assert error.value.code == "invalid_task"


@pytest.mark.parametrize(
    "profiles",
    [
        (),
        (replace(PROFILE, scripts=(("https://jobs.example.test/a.js", "a" * 64),)),),
        (replace(PROFILE, requests=(GET, replace(GET, url=GET.url + "?page=2"))),),
        (replace(PROFILE, requests=(replace(GET, body="{}"),)),),
    ],
)
def test_missing_or_incompatible_profile_never_falls_back(monkeypatch, profiles):
    monkeypatch.setattr(listing_reads, "PROFILES", profiles)
    with pytest.raises(JobError) as error:
        check_task(TASK | {"feed_only": True}, automatic=True)
    assert error.value.code == "invalid_feed_task"
    assert "one public GET" in error.value.message


def test_model_proposals_and_html_only_cannot_change_the_read_mode(monkeypatch):
    task, _ = check_task(TASK | {"feed_only": True})
    plan = json.dumps(
        dict(
            status="draft",
            area="body",
            record=dict(
                rows="li",
                fields={"title": {"selector": ".heading"}},
                unique_by="title",
                duplicates="deduplicate",
            ),
        )
    )
    with pytest.raises(JobError) as error:
        make_candidate(task, plan)
    assert error.value.code == "invalid_proposal"
    with pytest.raises(JobError) as error:
        make_candidate(task, static_only=True)
    assert error.value.code == "invalid_proposal"
    with pytest.raises(JobError) as error:
        prepare_listing(TASK | {"feed_only": True}, "client", Retrieval(static_only=True))
    assert error.value.code == "invalid_retrieval"
    monkeypatch.setattr(listing_reads, "PROFILES", (replace(PROFILE, title_selector=".other"),))
    with pytest.raises(JobError) as error:
        make_candidate(task)
    assert error.value.code == "invalid_feed_task"
