"""Select from existing capabilities. Evidence can narrow a plan, never grant access."""

from browser_to_mcp.models import MAX_LISTING_BATCHES


def infer_paging(task, view, job):
    """Only infer in-place continuation for an explicit count and an unambiguous feed."""
    if not job.get("infer_paging"):
        return task
    hints = view.get("observation", {}).get("pagination", [])
    if len(hints) != 1:
        return task
    hint = hints[0]
    if hint["mode"] == "scroll":
        area = next((n for n in view["nodes"] if n["id"] == hint["area"]), None)
        if "container" not in hint and not (area and area["attrs"].get("role") == "feed"):
            return task
    elif hint["mode"] != "load_more":
        return task
    return type(task).model_validate(
        task.model_dump() | {"paging_mode": hint["mode"], "max_pages": MAX_LISTING_BATCHES}
    )


def rank(task, view, *, static):
    """Return only fixed labels. Never include a site, field value or selector in reports."""
    evidence = view.get("observation", {})
    signals = evidence.get("signals", {})
    resources = evidence.get("resource_types", [])
    rendered = not static and (
        evidence.get("revision", 0) > 2 or bool({"xhr", "fetch"} & set(resources))
    )
    paths = []
    rejected = {}
    if task.inventory or task.details:
        paths.append("listing_and_details")
    if task.read_profile:
        paths.append("reviewed_search")
    else:
        rejected["reviewed_search"] = "no_grant"
    if task.frame_reads and view.get("frame_documents"):
        paths.append("reviewed_frames")
    else:
        rejected["reviewed_frames"] = "no_reviewed_document"
    if signals.get("open_roots") and not static:
        paths.append("open_shadow")
    else:
        rejected["open_shadow"] = "no_visible_root"
    semantic_rows = any(
        n["attrs"].get("role") in {"listitem", "row"} for n in view.get("nodes", [])
    )
    if semantic_rows and signals.get("repeated_groups"):
        paths.append("accessibility")
    paths.append("rendered_dom" if rendered else "visible_html")
    if not rendered:
        rejected["rendered_dom"] = "static_only" if static else "no_rendering_needed"
    if view.get("structured") == "matched":
        paths.append("structured_data")
    else:
        rejected["structured_data"] = (
            "conflict" if view.get("structured") == "conflict" else "unverified"
        )
    if signals.get("repeated_groups") or signals.get("links"):
        if "accessibility" not in paths:
            paths.append("accessibility")
    else:
        rejected["accessibility"] = "no_repeated_roles"
    return {
        "chosen": paths[0],
        "ranked": paths,
        "rejected": rejected,
        "paging": task.paging_mode or ("numbered" if task.max_pages > 1 else "first_batch"),
    }


def direct_proposal(task, view, *, selection=None):
    """Use a fixed selector only for one complete, corroborated list of visible titles."""
    if (
        (not selection and view.get("structured") != "matched")
        or view.get("structured") == "conflict"
        or task.shape != "array"
        or set(task.fields) != {"title"}
        or task.fields["title"].type != "string"
        or task.fields["title"].link_path_prefix
        or task.allow_empty
        or task.max_pages != 1
        or task.inputs
        or task.inventory
        or task.frame_reads
        or task.read_profile
        or (task.resource_hosts and not selection)
        or any(rule.resource_type != "stylesheet" for rule in task.resource_hosts)
        or (not selection and view.get("sampled_groups"))
        or any(n.get("open_root") for n in view["nodes"])
    ):
        return None
    nodes = view["nodes"]
    if selection:
        return _title_plan(task, "body", *selection)
    row = next((n for n in nodes if n["tag"] in {"article", "li"}), None)
    if not row or row["parent"] is None:
        return None
    area = nodes[row["parent"]]["tag"]
    headings = [
        n
        for n in nodes
        if n["parent"] == row["id"] and n["tag"] in {"h1", "h2", "h3", "h4", "h5", "h6"}
    ]
    if (
        area not in {"main", "ul", "ol", "section"}
        or sum(n["tag"] == area for n in nodes) != 1
        or len(headings) != 1
        or any(n["text"] == "[omitted]" for n in nodes)
    ):
        return None
    return _title_plan(task, area, row["tag"], headings[0]["tag"])


def _title_plan(task, area, rows, selector):
    return dict(
        status="draft",
        area=area,
        record=dict(
            rows=rows,
            fields={"title": {"selector": selector}},
            unique_by=task.unique_by,
            duplicates="deduplicate" if task.unique_by else "reject",
        ),
    )
