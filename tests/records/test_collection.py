"""Paging hints do not authorize actions. A reviewed plan owns filtering and progress."""

from types import SimpleNamespace

import pytest

from browser_to_mcp.capabilities.pagination import detect_paging
from browser_to_mcp.models import ListingFilter
from browser_to_mcp.operations.collection import Collection, CollectionFailure


def node(index, parent, tag, text="", **kwargs):
    return dict(id=index, parent=parent, tag=tag, text=text, attrs={}, **kwargs)


def listing():
    return [
        node(0, None, "body"),
        node(1, 0, "main"),
        node(2, 1, "section"),
        node(3, 2, "article"),
        node(4, 2, "article"),
    ]


@pytest.mark.parametrize("layout", ["section", "table"])
@pytest.mark.parametrize("mode", ["next", "load_more", "numbered", "inner", "page"])
def test_nearest_pager_wins_and_conflicting_controls_are_ambiguous(layout, mode):
    nodes = listing()
    if layout == "table":
        nodes[2]["tag"] = "tbody"
        nodes[3]["tag"] = nodes[4]["tag"] = "tr"
    nodes.append(node(5, 1, "nav"))
    if mode == "inner":
        nodes[2]["inner_scroll"] = True
    elif mode == "load_more":
        nodes.append(node(6, 5, "button", "Load more", load_button=True))
    elif mode in {"next", "numbered"}:
        link = node(6, 5, "a", "Next" if mode == "next" else "2")
        link["attrs"]["href"] = "?page=2"
        nodes.append(link)
    (hint,) = detect_paging(nodes, scrollable=True)
    assert hint["area"] == 2
    if mode in {"inner", "page"}:
        assert hint["mode"] == "scroll"
        assert hint.get("container") == (2 if mode == "inner" else None)
    else:
        assert hint["mode"] == mode and hint["control"] == 6 and hint["scope"] == 1
        nodes.append(node(7, 0, "button", "Load more", load_button=True))
        assert detect_paging(nodes, scrollable=True) == [hint]
        nodes.append(node(8, 1, "button", "Load more", load_button=True))
        assert detect_paging(nodes, scrollable=True)[0]["mode"] == "ambiguous"
        nodes[-1]["unsafe_control"] = True
        assert detect_paging(nodes, scrollable=True) == [hint]


def collection(filters=()):
    step = SimpleNamespace(
        id="roles",
        record=SimpleNamespace(unique_by="title"),
        paging=SimpleNamespace(mode="scroll", filters=filters),
    )
    return Collection(step)


def test_filter_before_identity_count_keeps_first_qualifying_row():
    acc = collection(
        [
            ListingFilter(field="pay", op="gte", value=10),
            ListingFilter(field="city", op="contains", value="north"),
        ]
    )
    low = dict(title="Cook", city="North", pay=5)
    high = low | {"pay": 11}
    teacher = high | {"title": "Teacher"}
    assert acc.consume([low, high, high], {"end": False}) == [high]
    assert acc.consume([high, teacher], {"end": True}) == [teacher]
    assert (acc.inspected, acc.matched, len(acc.seen)) == (4, 3, 2)


@pytest.mark.parametrize("order", ["ACB", "AB", "BCD", "CAB"])
def test_reordered_missing_or_repeated_positions_are_refused(order):
    acc = collection()
    acc.consume([dict(title=i) for i in "ABC"], {"positions": [1, 2, 3], "end": False})
    with pytest.raises(CollectionFailure, match="changed"):
        acc.consume(
            [dict(title=i) for i in order],
            {"positions": list(range(1, len(order) + 1)), "end": True},
        )


def test_reordered_window_without_positions_needs_a_new_read():
    acc = collection()
    acc.consume([dict(title=i) for i in "ABC"], {"end": False})
    with pytest.raises(CollectionFailure, match="changed"):
        acc.consume([dict(title=i) for i in "BCAD"], {"end": True})
