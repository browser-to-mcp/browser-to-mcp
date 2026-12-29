"""A repair changes selectors, never the original task or independent answers."""

from copy import deepcopy

import pytest
from evaluation_site import answers, candidate

from browser_to_mcp.loader import LoadedWorkflow, manifest_digest
from browser_to_mcp.models import Workflow
from browser_to_mcp.repair.contract import repair_plan, review_change
from browser_to_mcp.verification.assertions import origin

BASE = "https://shop.example.org"
PIN = "sha256:" + "1" * 64


def listing():
    data = candidate(BASE)
    data["inputs"] = {}
    data["permissions"] = {"allowed_domains": ["shop.example.org"], "static_only": True}
    data["steps"][0]["url"] = BASE + "/catalog"
    del data["steps"][1]["paging"], data["outputs"]["collection"]
    return data


def proposed():
    data = listing()
    data["steps"][1]["record"]["fields"]["price_text"]["selector"] = ".cost"
    workflow = Workflow.model_validate(data)
    return LoadedWorkflow(workflow, manifest_digest(workflow))


def test_review_shows_only_changed_selectors():
    old = Workflow.model_validate(listing())
    new = proposed().workflow
    new.steps[1].selector = "main"
    new.steps[1].record.rows = ".card"
    assert review_change(old, new) == {
        "steps": [
            dict(path="steps.products.selector", before="#results", after="main"),
            dict(path="steps.products.record.rows", before="article.product", after=".card"),
            dict(
                path="steps.products.record.fields.price_text.selector",
                before=".price",
                after=".cost",
            ),
        ],
        "inputs": [],
        "outputs": [],
        "permissions": [],
    }
    assert old.steps[1].selector == "#results" and new.steps[1].selector == "main"
    with pytest.raises(ValueError, match="did not change"):
        review_change(old, old)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("steps.0.url", "https://other.example.org/private"),
        ("permissions.allowed_domains", ["shop.example.org", "other.example.org"]),
        ("permissions.static_only", False),
        ("permissions.submit_forms", True),
        ("inputs", {"filter": {"type": "string"}}),
        ("outputs.products.allow_empty", False),
        ("outputs.products.items.properties.price_text.description", "Wholesale price"),
        ("outputs.products.items.properties.title.sensitive", True),
        ("success.0.assertion", "output_not_empty"),
        ("steps.1.record.fields.product_url.path_prefix", "/"),
        ("steps.1.record.fields.title.source", "text"),
        ("steps.1.record.empty_selector", ".hidden"),
        ("steps.1.record.unique_by", "title"),
        ("steps.1.timeout_seconds", 60),
        ("steps.1.paging", candidate(BASE)["steps"][1]["paging"]),
        ("steps.1.selector", "catalog-card >>> main"),
    ],
)
def test_selector_edit_cannot_hide_other_changes(path, value):
    original = Workflow.model_validate(listing())
    data = proposed().workflow.model_dump(mode="json")
    node = data
    *parts, key = path.split(".")
    for part in parts:
        node = node[int(part)] if isinstance(node, list) else node[part]
    node[key] = value
    altered = Workflow.model_validate(data)
    with pytest.raises(ValueError) as error:
        review_change(original, altered)
    assert "other.example.org" not in str(error.value)


@pytest.fixture
def plan():
    known = dict(
        id="shown",
        covers=["demonstration"],
        inputs={},
        expected=dict(outcome="outputs", outputs={"products": answers(BASE)["products"]}),
    )
    regression = deepcopy(known)
    regression.update(
        id="renamed", covers=["changed_page"], fixture_html='<main class="cost">Sample</main>'
    )
    baseline = dict(
        name="Fixed catalog",
        mode="controlled",
        requirements_source="List products in page order",
        expectations_source="Independent catalog list",
        cases=[known],
    )
    return baseline, regression


@pytest.mark.parametrize("generated", [False, True])
def test_copy_original_plan_and_pin_regression_first(plan, generated):
    original, case = plan
    candidate = proposed()
    if generated:
        old = Workflow.model_validate(listing())
        original["proposed_for"] = origin(
            LoadedWorkflow(old, manifest_digest(old)), "sha256:" + "2" * 64
        ).model_dump()
    extended = repair_plan(original, case, candidate, PIN)
    assert extended["mode"] == "mixed"
    assert extended["cases"] == [case, *original["cases"]]
    if generated:
        assert extended["proposed_for"] == origin(candidate, PIN).model_dump()
    else:
        assert "proposed_for" not in extended
    extended["cases"][1]["inputs"]["q"] = "new"
    assert original["cases"][0]["inputs"] == {} and original["mode"] == "controlled"


@pytest.mark.parametrize(
    "change",
    [
        {"id": "shown"},
        {"required": False},
        {"skip_reason": "private"},
        {"blocked_reason": "private"},
        {"inputs": {"filter": "private"}},
        {"fixture_html": None},
        {"fixture_html": "   "},
        {"fixture_feed": {"unexpected": "private"}},
        {"covers": ["zero_results"]},
        {"expected": {"outcome": "error", "category": "runtime", "path": "steps.products"}},
        {"expected": {"outcome": "outputs", "outputs": {"products": []}}},
        {"extra": "private"},
    ],
)
def test_require_independent_nonempty_regression(plan, change):
    original, case = plan
    with pytest.raises(ValueError) as error:
        repair_plan(original, case | change, proposed(), PIN)
    assert "private" not in str(error.value)


def test_no_relabelled_fixture_or_changed_answer(plan):
    original, case = plan
    repaired = repair_plan(original, case, proposed(), PIN)
    with pytest.raises(ValueError):
        repair_plan(repaired, case | {"id": "again"}, proposed(), PIN)
    case["expected"]["outputs"]["products"].reverse()
    with pytest.raises(ValueError):
        repair_plan(original, case, proposed(), PIN)
