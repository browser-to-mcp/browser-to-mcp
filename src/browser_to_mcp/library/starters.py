"""Offer a review command only for an intact, matching starter in the npm install."""

import json
import re
from pathlib import Path

from browser_to_mcp.compiler import SchemaCompilationError, compile_workflow
from browser_to_mcp.connect import _launcher
from browser_to_mcp.evaluation.service import digest, read_bytes
from browser_to_mcp.jobs.candidate import MAX_SOURCE_BYTES, check_candidate
from browser_to_mcp.jobs.models import JobError

from .matching import ListingTask, mismatch


def matching_starters(task: ListingTask) -> list[str]:
    try:
        launcher = _launcher()
        if len(launcher) != 2:
            return []
        dist = Path(launcher[1]).parent
        manifest = json.loads(read_bytes(dist / "engine/manifest.json"))
        catalogs = manifest["catalogs"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    if not isinstance(catalogs, dict):
        return []

    names = []
    for name, pins in catalogs.items():
        if not re.fullmatch("[a-z][a-z0-9_]{0,63}", name) or not isinstance(pins, dict):
            continue
        try:
            source = read_bytes(dist / "templates" / f"{name}.yaml", MAX_SOURCE_BYTES)
            plan = read_bytes(dist / "templates" / f"{name}.json")
            if digest(source) != pins.get("workflow") or digest(plan) != pins.get("plan"):
                continue
            loaded, _ = check_candidate(source.decode())
            if mismatch(task, compile_workflow(loaded)) is None:
                names.append(name)
        except (OSError, ValueError, JobError, SchemaCompilationError):
            continue
    return sorted(names)
