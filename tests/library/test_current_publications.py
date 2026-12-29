"""Offline checks for the approval boundary between a saved-task lookup and replay."""

from dataclasses import replace

import pytest
from evaluation_site import write_candidate
from test_feed_publication import draft

from browser_to_mcp import listing_reads
from browser_to_mcp.library import store


@pytest.fixture
def approved(tmp_path, monkeypatch):
    monkeypatch.setenv("BROWSER_TO_MCP_HOME", str(tmp_path / "runtime"))
    profile = listing_reads.Profile(
        "board",
        "http://127.0.0.1/board",
        (listing_reads.Read("http://127.0.0.1/feed", "fetch"),),
        ("jobs",),
        "role",
        10,
        ".title",
    )
    monkeypatch.setattr(listing_reads, "PROFILES", (profile,))
    # Exercise real publication and approval records without running an evaluation browser.
    monkeypatch.setattr(store, "snapshot", lambda directory: "{}")
    monkeypatch.setattr(store, "verify", lambda *args: None)
    library = store.Library(tmp_path / "library")
    source = write_candidate(tmp_path / "candidate.yaml", draft(profile))
    tool = library.import_draft(source, origin="test")["tool"]["id"]
    publish(library, tool, 1)
    (loaded,) = library.published()
    return library, loaded, source


def publish(library, tool, version):
    tested = library.attach_tests(tool, version, library.directory, store.digest(b"plan"))
    library.activate(
        tool,
        version,
        revision=tested["tool"]["revision"],
        candidate_sha256=tested["version"]["sha"],
        approve=True,
    )


def test_draft_does_not_invalidate_live_version_but_republication_and_retirement_do(approved):
    library, first, source = approved
    tool = first.publication.tool_id
    library.import_draft(source, origin="identical bytes", tool_id=tool)
    assert library.is_current(first)
    publish(library, tool, 2)
    assert not library.is_current(first)
    (second,) = library.published()
    assert library.is_current(second)
    library.retire(tool, revision=library.list()[0]["revision"])
    assert not library.is_current(second)


def test_recheck_does_not_write_evidence_or_reuse_revoked_profile(approved, monkeypatch):
    library, loaded, _ = approved
    monkeypatch.setattr(store, "verify", lambda *args: pytest.fail("recreated evidence"))
    assert library.is_current(loaded)
    monkeypatch.setattr(listing_reads, "PROFILES", ())
    assert not library.is_current(loaded)


@pytest.mark.parametrize(
    "change",
    [
        "DELETE FROM approvals",
        "UPDATE tools SET name='renamed'",
        "UPDATE states SET state='tested'",
        "UPDATE versions SET source=source || ' '",
        "UPDATE versions SET sha='changed'",
        "UPDATE versions SET manifest='changed'",
        "UPDATE evidence SET files='changed'",
        "UPDATE evidence SET pin='changed'",
        "UPDATE approvals SET evidence_sha='changed'",
    ],
)
def test_publication_invalidated_after_lookup(approved, change):
    library, loaded, _ = approved
    with library.connection(write=True) as db:
        db.execute(change)
    assert not library.is_current(loaded)


def test_modified_snapshot_and_unpublished_candidate_cannot_run(approved):
    library, loaded, _ = approved
    assert not library.is_current(replace(loaded, publication=None))
    assert not library.is_current(replace(loaded, manifest_digest="changed"))
    loaded.workflow.steps[0].url += "?changed"
    assert not library.is_current(loaded)


def test_missing_database_fails_closed_without_recreating_it(approved):
    library, loaded, _ = approved
    library.path.unlink()
    assert not library.is_current(loaded)
    assert not library.path.exists()


def test_changed_proof_only_invalidates_the_affected_publication(approved):
    library, first, source = approved
    source.write_text(source.read_text().replace("name: read_titles", "name: other_titles"))
    other_id = library.import_draft(source, origin="second search")["tool"]["id"]
    publish(library, other_id, 1)
    other, _ = library.published()
    assert library.is_current(first) and library.is_current(other)

    # Even internally consistent replacement bytes differ from the verified snapshot.
    replacement = store.digest(b"{ }")
    with library.connection(write=True) as db:
        db.execute("UPDATE evidence SET files='{ }', sha=? WHERE tool=?", (replacement, other_id))
        db.execute("UPDATE approvals SET evidence_sha=? WHERE tool=?", (replacement, other_id))
    assert not library.is_current(other)
    assert library.is_current(first)
