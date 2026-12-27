"""Real scrolling of local lists which reuse their visible nodes."""

import asyncio

import pytest
from paging_site import contract, write_contract

from browser_to_mcp.replay import WorkflowExecutionError, replay_workflow


def read(site, tmp_path, scenario, layout="cards", mode="scroll", count=20):
    data = contract(site.base, layout=layout, style=mode)
    data["inputs"]["count"] = {"type": "integer", "required": False}
    step = data["steps"][1]
    paging = step["paging"]
    paging.pop("page_path")
    paging.update(mode=mode, control_scope="main")
    if mode == "scroll":
        paging.pop("next_selector")
        if scenario.startswith("inner"):
            paging["container_selector"] = "#panel"
    else:
        paging["next_selector"] = "button.more"
    step["record"]["unique_by"] = "title"
    loaded = write_contract(tmp_path / "window.yaml", data)
    inputs = ["case=window_" + scenario]
    if count:
        inputs.append(f"count={count}")
    return asyncio.run(replay_workflow(loaded, inputs, tmp_path / "traces"))


@pytest.mark.parametrize("layout", ["cards", "list"])
@pytest.mark.parametrize(
    "scenario,mode",
    [
        ("inner", "scroll"),
        ("inner_plain", "scroll"),
        ("footer_plain", "scroll"),
        ("button", "load_more"),
    ],
)
def test_constant_window_keeps_the_first_twenty_distinct_titles(
    paging_site, tmp_path, layout, scenario, mode
):
    result = read(paging_site, tmp_path, scenario, layout, mode)
    assert [r["title"] for r in result.outputs["products"]] == [f"Job {i}" for i in range(1, 21)]
    assert result.outputs["collection"] == dict(
        pages_read=2, complete=False, stop_reason="requested_count"
    )
    assert not paging_site.hits["forbidden"]
    assert result.verification["products"].source_exhausted is False


@pytest.mark.parametrize(
    "scenario,reason",
    [("stall", "stalled"), ("duplicate", "ambiguous"), ("skip", "source_changed")],
)
def test_unverified_window_never_claims_success(paging_site, tmp_path, scenario, reason):
    with pytest.raises(WorkflowExecutionError) as error:
        read(paging_site, tmp_path, scenario, mode="load_more")
    report = error.value.verification["products"]
    assert report.stop_reason == reason and report.returned == 0
    assert report.source_exhausted is None


def test_no_count_does_not_touch_ambiguous_buttons(paging_site, tmp_path):
    result = read(paging_site, tmp_path, "duplicate", mode="load_more", count=None)
    assert len(result.outputs["products"]) == 17
    assert result.outputs["collection"]["stop_reason"] == "first_page"


@pytest.mark.parametrize("layout", ["cards", "table"])
def test_numbered_controls_follow_only_the_next_number(paging_site, tmp_path, layout):
    data = contract(paging_site.base, layout=layout)
    data["steps"][1]["paging"]["numbered"] = True
    loaded = write_contract(tmp_path / "numbers.yaml", data)
    result = asyncio.run(replay_workflow(loaded, ["case=numbers"]))
    assert len(result.outputs["products"]) == 3
    assert result.outputs["collection"]["complete"]
    assert not paging_site.hits["forbidden"]


def test_filtered_window_reports_matches_separately(paging_site, tmp_path):
    data = contract(paging_site.base)
    data["steps"][1]["paging"]["filters"] = [dict(field="title", op="contains", value="RED")]
    loaded = write_contract(tmp_path / "filtered.yaml", data)
    result = asyncio.run(replay_workflow(loaded, ["case=full"]))
    report = result.verification["products"]
    assert (report.inspected, report.valid_matches, report.returned) == (4, 1, 1)
    assert result.outputs["products"][0]["title"] == "Red Notebook"


def test_disagreeing_button_labels_cannot_trigger_navigation(paging_site, tmp_path):
    with pytest.raises(WorkflowExecutionError, match="could not advance safely"):
        read(paging_site, tmp_path, "mismatch", mode="load_more")
    assert not paging_site.hits["forbidden"]


@pytest.mark.parametrize(
    "condition",
    [
        dict(field="unknown", op="eq", value="north"),
        dict(field="title", op="gte", value=1),
        dict(field="title", op="contains", value=1),
        dict(field="title", op="eq", value=" "),
        dict(field="title", op="eval", value="x"),
    ],
)
def test_invalid_filters_are_rejected_before_navigation(paging_site, tmp_path, condition):
    from browser_to_mcp.validation import WorkflowValidationError

    data = contract(paging_site.base)
    data["steps"][1]["paging"]["filters"] = [condition]
    with pytest.raises(WorkflowValidationError):
        write_contract(tmp_path / "bad.yaml", data)
    assert not paging_site.hits
