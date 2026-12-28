"""Review the saved feed rules without visiting the site or starting a worker."""

import json
from uuid import uuid4

import pytest
import yaml

from browser_to_mcp import listing_reads
from browser_to_mcp.builder.contracts import check_task, make_candidate
from browser_to_mcp.cli import run
from browser_to_mcp.jobs.models import QUESTION_TEXT, Budgets
from browser_to_mcp.library.store import Library


@pytest.fixture
def task(monkeypatch):
    profile = listing_reads.Profile(
        "roles",
        "https://board.example.test/jobs",
        (listing_reads.Read("https://feed.example.test/private-path", "fetch"),),
        ("jobs",),
        "title",
        25,
        ".title",
    )
    monkeypatch.setattr(listing_reads, "PROFILES", (profile,))
    return {
        "name": "list_titles",
        "description": "Read job titles",
        "start_url": profile.page,
        "allowed_domains": ["board.example.test"],
        "inputs": {},
        "fields": {"title": {"description": "Job title"}},
        "shape": "array",
        "feed_only": True,
    }


def test_feed_review_explains_title_counts_and_order(store, task, tmp_path, capsys):
    job = store.start_task(str(uuid4()), task, Budgets())
    assert job["feed_only"]
    store.claim()
    loaded, data = make_candidate(store.read_task(store.internal(job["id"])))
    store.save_draft(job["id"], data, loaded.manifest_digest)
    ready = store.ask(job["id"], "review_draft", "finish", ready=True)
    draft = tmp_path / "titles.yaml"
    draft.write_bytes(data)
    assert run(["dry-run", str(draft)]) == 0
    plan = json.loads(capsys.readouterr().out)
    review = Library(tmp_path / "library").import_draft(draft, origin="controlled test")
    notice = review["feed_notice"]
    assert plan["feed_notice"] == notice and notice in ready["question"]["prompt"]
    assert "Site scripts stay off" in notice and "Each title appears once" in notice
    assert "share a title" in notice and "order on screen may differ" in notice
    assert "private-path" not in json.dumps([ready, plan, review])
    assert review["approval"] is None and review["tool"]["live"] is None


@pytest.mark.parametrize("mode", ["keep", "reject", "ordinary"])
def test_review_respects_existing_workflow_rules(store, task, mode):
    _, data = make_candidate(check_task(task)[0])
    workflow = yaml.safe_load(data)
    if mode == "ordinary":
        del workflow["permissions"]["feed_only"]
    else:
        record = workflow["steps"][-1]["record"]
        record.pop("unique_by")
        record["duplicates"] = mode
    job = store.start(str(uuid4()), yaml.safe_dump(workflow), Budgets())
    store.claim()
    question = store.ask(job["id"], "review_draft", "finish", ready=True)["question"]
    if mode == "ordinary":
        assert "feed_only" not in job
        assert question["prompt"] == QUESTION_TEXT["review_draft"][0]
    else:
        assert "Each title appears once" not in question["prompt"]
        assert ("including repeats" if mode == "keep" else "stops the read") in question["prompt"]
