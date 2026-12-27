"""Expose only ordered, value-free evidence from the current document."""


def dependencies(navigation):
    events = []
    for event in navigation.events:
        if event.kind in {"document", "redirect"}:
            scope = "document"
        elif event.kind in {"required", "reviewed_script", "reviewed_read"}:
            scope = "required"
        elif event.kind == "asset" or event.kind.startswith("blocked_"):
            scope = "optional" if event.kind != "blocked_post" else "refused"
        else:
            scope = "policy"
        entry = {"scope": scope, "event": event.kind}
        if event.status is not None:
            entry["status"] = event.status
        events.append(entry)
    if navigation.status and not any(e["scope"] == "document" for e in events):
        events = [
            {"scope": "document", "event": "document", "status": navigation.status},
            *events[-15:],
        ]
    return events
