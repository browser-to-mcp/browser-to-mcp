"""Derive bounded accessibility hints from visible nodes without reading form values."""

from collections import defaultdict
from dataclasses import dataclass

ROLES = {
    "a": "link",
    "button": "button",
    "main": "main",
    "article": "article",
    "ol": "list",
    "ul": "list",
    "li": "listitem",
    "table": "table",
    "tr": "row",
    "td": "cell",
    **{f"h{i}": "heading" for i in range(1, 7)},
}


@dataclass(frozen=True, slots=True)
class AccessibleNode:
    id: int
    parent: int | None
    role: str
    name: str
    link: bool


def describe(nodes: list[dict]) -> list[AccessibleNode]:
    """Use labels and visible children only. Never resolve external label references."""
    children = defaultdict(list)
    for node in nodes:
        if node["text"]:
            children[node["parent"]].append(node["text"])

    items = []
    for node in nodes:
        attrs = node["attrs"]
        role = attrs.get("role") or ROLES.get(node["tag"])
        if not role or (node["tag"] == "a" and "href" not in attrs and "role" not in attrs):
            continue
        name = (
            attrs.get("aria-label")
            or node["text"]
            or " ".join(children[node["id"]][:3])
            or attrs.get("title", "")
        )
        items.append(
            AccessibleNode(node["id"], node["parent"], role[:64], name[:128], "href" in attrs)
        )
    return items
