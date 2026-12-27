"""Exercise the normal evaluation, approval and published-tool boundary in a temp library."""

import asyncio
import json

import pytest
from lookup_site import EXPECTED, check, contract, write

from browser_to_mcp import load_workflow
from browser_to_mcp.evaluation.service import digest, evaluate
from browser_to_mcp.library.store import Library, LibraryError
from browser_to_mcp.server import create_server


def plan():
    return dict(
        name="Fictional book lookup",
        requirements_source="Catalogue contract",
        expectations_source="Handwritten book answers",
        mode="controlled",
        not_applicable={
            "combined_filters": "One ID only",
            "multiple_pages": "Single book",
            "zero_results": "All four scalar outputs required",
        },
        cases=[
            dict(
                id="first",
                covers=["demonstration"],
                inputs={"item": "book-42"},
                expected=dict(outcome="outputs", outputs=EXPECTED["book-42"]),
            ),
            dict(
                id="second",
                covers=["changed_inputs"],
                inputs={"item": "book-43"},
                expected=dict(outcome="outputs", outputs=EXPECTED["book-43"]),
            ),
            dict(
                id="fallback",
                covers=["changed_page"],
                inputs={"item": "missing"},
                expected=dict(outcome="outputs", outputs=EXPECTED["book-42"]),
            ),
            dict(
                id="invalid",
                covers=["invalid_input"],
                inputs={},
                expected=dict(outcome="error", category="input", path="inputs"),
            ),
        ],
    )


def test_publication_is_bound_to_the_exact_lookup(tmp_path, site, launches):
    raw = contract(site)
    source = write(tmp_path, raw)
    library = Library(tmp_path / "library")
    draft = library.import_draft(source, origin="Controlled catalogue")
    tool = draft["tool"]["id"]
    assert draft["workflow"]["http"] == raw["http"]
    suite = tmp_path / "plan.json"
    suite.write_text(json.dumps(plan()))
    pin = digest(suite.read_bytes())
    evidence = tmp_path / "evidence"
    report = asyncio.run(evaluate(source, suite, evidence, pin))
    assert report.eligible, report.blockers
    assert [case.methods for case in report.observations] == [
        ["http"],
        ["http"],
        ["http", "playwright"],
        [],
    ]
    launches.assert_awaited_once()
    review = library.attach_tests(tool, 1, evidence, pin)
    assert review["version"]["state"] == "tested"
    assert not library.published()
    identity = dict(revision=review["tool"]["revision"], candidate_sha256=review["version"]["sha"])
    with pytest.raises(LibraryError, match="Explicit approval"):
        library.activate(tool, 1, **identity)
    library.activate(tool, 1, approve=True, **identity)
    published = library.published()
    server = create_server(published, tmp_path / "calls")

    async def invoke():
        [registered] = await server.list_tools()
        await server.call_tool(registered.name, {"item": "book-42"})

    asyncio.run(invoke())
    trace = json.loads(next((tmp_path / "calls").glob("*.json")).read_text())
    assert trace["metadata"]["publication"]["version"] == 1
    assert trace["final_method"] == "http"
    check(trace["outputs"], EXPECTED["book-42"])
    launches.assert_awaited_once()
    for version, key in enumerate(("url", "fields", "timeout_seconds"), start=2):
        changed = contract(site)
        config = changed["http"]
        if key == "url":
            config["url"] += "?edition=2"
        elif key == "fields":
            config["fields"]["price"] = "discount"
        else:
            config["timeout_seconds"] = 1
        source = write(tmp_path, changed)
        assert load_workflow(source).manifest_digest != published[0].manifest_digest
        newer = library.import_draft(source, tool_id=tool, origin="Changed lookup")
        assert newer["approval"] is None
        assert newer["version"]["sha"] != identity["candidate_sha256"]
        result = library.attach_tests(tool, version, evidence, pin)
        assert result["version"]["state"] == "failed"
        assert library.published() == published
