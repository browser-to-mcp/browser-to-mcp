"""Find nearby paging controls in a bounded observation. Hints grant no access."""

import re
from collections import Counter


def _control(node: dict) -> str | None:
    attrs = node["attrs"]
    if node.get("unsafe_control"):
        return None
    label = (attrs.get("aria-label") or node["text"]).strip().casefold()
    if (
        node["tag"] == "button"
        and node.get("load_button")
        and (not node["text"] or label == node["text"].strip().casefold())
        and re.fullmatch(r"(load|show|view) more( (results|jobs|items|products))?", label)
    ):
        return "load_more"
    if node["tag"] == "a" and attrs.get("href"):
        if node.get("next_link") or re.fullmatch(r"next( page)?[ ›»→]*", label):
            return "next"
        if node["text"].strip() == "2":
            return "numbered"
    return None


def detect_paging(nodes: list[dict], *, scrollable: bool) -> list[dict]:
    """Rank controls by their closest shared ancestor with each candidate list."""
    by_id = {node["id"]: node for node in nodes}

    def path(node):
        result = []
        while node and len(result) < 64:
            result.append(node["id"])
            node = by_id.get(node["parent"])
        return result

    paths = {node["id"]: path(node) for node in nodes}
    repeated = Counter((node["parent"], node["tag"]) for node in nodes)
    areas = {
        parent
        for (parent, tag), n in repeated.items()
        if parent is not None and n >= 2 and tag in {"article", "tr", "li"}
    }
    areas.update(n["id"] for n in nodes if n.get("listing_area"))
    controls = [(node, mode) for node in nodes if (mode := _control(node))]
    hints = []
    for area in sorted(areas):
        ancestors = paths[area]
        if any(by_id[i]["tag"] in {"nav", "aside", "header", "footer", "form"} for i in ancestors):
            continue
        nearby = []
        for node, mode in controls:
            chain = paths[node["id"]]
            if any(by_id[i]["tag"] in {"aside", "header", "form", "article", "tr"} for i in chain):
                continue
            if mode == "numbered" and not any(
                by_id[i]["tag"] == "nav" or by_id[i].get("pagination_group") for i in chain
            ):
                continue
            common = next((i for i in ancestors if i in chain), None)
            if common is None or any(
                i in areas and i not in ancestors for i in chain[: chain.index(common)]
            ):
                continue
            nearby.append((ancestors.index(common), node["id"], mode))
        hint = {"area": area}
        if nearby:
            distance = min(item[0] for item in nearby)
            best = [(control, mode) for d, control, mode in nearby if d == distance]
            hint["scope"] = ancestors[distance]
            if len(best) == 1:
                hint["control"], hint["mode"] = best[0]
            else:
                hint["mode"] = "ambiguous"
        elif containers := [i for i in ancestors if by_id[i].get("inner_scroll")]:
            hint.update(mode="scroll", container=containers[0])
        elif scrollable:
            hint["mode"] = "scroll"
        else:
            continue
        hints.append(hint)
        if len(hints) == 8:
            break
    return hints
