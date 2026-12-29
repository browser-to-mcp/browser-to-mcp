"""Single-page compatibility checks for approved tools and bundled starter suggestions."""

import json

import pytest
from evaluation_site import candidate, write_candidate

from browser_to_mcp.compiler import compile_workflow
from browser_to_mcp.library import store
from browser_to_mcp.library.matching import ListingTask, mismatch
from browser_to_mcp.library.starters import matching_starters
from browser_to_mcp.loader import load_workflow

BASE = "http://127.0.0.1:8080"


def listing(base=BASE, name="products"):
    data = candidate(base)
    data["name"] = name
    del data["steps"][-1]["paging"], data["outputs"]["collection"]
    return data


def request(base=BASE):
    return {
        "start_url": base + "/catalog?q={{query}}&color={{color}}",
        "inputs": {"query": "red", "color": "all"},
        "fields": {
            "title": {},
            "price_text": {},
            "product_url": {"link_path_prefix": "/products/"},
        },
        "unique_by": "product_url",
    }


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"start_url": request()["start_url"].replace("/catalog", "/catalog/next")}, "page"),
        ({"start_url": request()["start_url"] + "&sort=desc"}, "page"),
        ({"start_url": request()["start_url"].replace("8080", "8081")}, "page"),
        ({"inputs": {"query": False, "color": "all"}}, "inputs"),
        ({"inputs": {"query": "", "color": "all"}}, "inputs"),
        ({"allowed_domains": ["127.0.0.1", "assets.example.org"]}, "permissions"),
        ({"static_only": True}, "permissions"),
        ({"unique_by": "title"}, "duplicates"),
        ({"duplicates": "reject"}, "duplicates"),
        ({"count": 11}, "count"),
        ({"fields": {"product_url": {}}}, "fields"),
        ({"fields": request()["fields"] | {"title": {"nullable": True}}}, "fields"),
        ({"fields": request()["fields"] | {"title": {"type": "number"}}}, "fields"),
        ({"fields": request()["fields"] | {"product_url": {"link_path_prefix": "/"}}}, "fields"),
    ],
)
def test_full_contract_required(tmp_path, changes, reason):
    item = compile_workflow(load_workflow(write_candidate(tmp_path / "test.yaml", listing())))
    assert mismatch(ListingTask(**request()), item) is None
    assert mismatch(ListingTask(**(request() | changes)), item) == reason


def test_numeric_input_cannot_silently_change_the_requested_url(tmp_path):
    data = listing()
    data["inputs"]["query"] = {"type": "number"}
    item = compile_workflow(load_workflow(write_candidate(tmp_path / "test.yaml", data)))
    task = request()
    task["inputs"]["query"] = 7
    assert mismatch(ListingTask(**task), item) == "inputs"
    task["inputs"]["query"] = 7.0
    assert mismatch(ListingTask(**task), item) is None


def test_starter_requires_both_pins_and_the_same_contract(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    (dist / "templates").mkdir(parents=True)
    (dist / "engine").mkdir()
    argv = [str(tmp_path / "node"), str(dist / "index.js")]
    monkeypatch.setenv("BROWSER_TO_MCP_LAUNCHER", json.dumps(argv))
    path = write_candidate(dist / "templates/example.yaml", listing())
    cases = path.with_suffix(".json")
    cases.write_bytes(b"{}")
    pins = {"workflow": store.digest(path.read_bytes()), "plan": store.digest(cases.read_bytes())}
    (dist / "engine/manifest.json").write_text(json.dumps({"catalogs": {"example": pins}}))
    task = ListingTask(**request())
    assert matching_starters(task) == ["example"]
    assert not matching_starters(ListingTask(**request(), static_only=True))
    for file in (path, cases):
        source = file.read_bytes()
        file.write_bytes(source + b" ")
        assert not matching_starters(task)
        file.write_bytes(source)
