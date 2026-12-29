"""The local owner can inspect and test a repair. Activation stays in library publish."""

import asyncio
import json
from pathlib import Path

from browser_to_mcp.library.store import LibraryError

from . import service


def add_repair_parser(commands):
    parser = commands.add_parser("repair", help="Review a broken listing without retrying it.")
    actions = parser.add_subparsers(dest="repair_action", required=True)
    inspect = actions.add_parser("inspect", help="Explain a trace or MCP error offline.")
    inspect.add_argument("trace", type=Path)
    inspect.add_argument(
        "--confirm-layout",
        action="store_true",
        help="I independently confirmed that the results area moved.",
    )
    inspect.add_argument(
        "--export",
        type=Path,
        help="Write a private starting copy and case template in a new directory.",
    )
    propose = actions.add_parser("propose", help="Save a selector change as a new offline draft.")
    propose.add_argument("trace", type=Path)
    propose.add_argument("candidate", type=Path)
    propose.add_argument("regression", type=Path)
    propose.add_argument("--revision", type=int, required=True)
    propose.add_argument("--confirm-layout", action="store_true", required=True)
    propose.add_argument(
        "--attempt-limit",
        type=int,
        required=True,
        help="Total accepted drafts for this publication, from 1 to 3.",
    )
    propose.add_argument(
        "--max-seconds",
        type=int,
        required=True,
        help="Time allowed for each complete evaluation, from 1 to 300 seconds.",
    )
    for action in ("review", "test", "cancel"):
        cmd = actions.add_parser(action)
        cmd.add_argument("tool_id")
        cmd.add_argument("version", type=int)
        if action != "review":
            cmd.add_argument("--revision", type=int, required=True)
        if action == "test":
            cmd.add_argument("--plan-sha256", required=True)
            cmd.add_argument(
                "--approve-plan",
                action="store_true",
                required=True,
                help="Run the reviewed cases. This may read the original site.",
            )


def _export(library, result, directory):
    if not result["repairable"]:
        raise LibraryError(result["message"])
    approved = library.review(result["tool_id"], result["version"])
    if approved["tool"]["revision"] != result["revision"]:
        raise LibraryError(service.STALE)
    plan = json.loads(approved["evidence"]["plan.json"])
    example = next(
        c
        for c in plan["cases"]
        if "demonstration" in c["covers"]
        and c.get("required", True)
        and c["expected"]["outcome"] == "outputs"
    )
    used = {c["id"] for c in plan["cases"]}
    case_id = "changed_layout"
    index = 1
    while case_id in used:
        index += 1
        case_id = f"changed_layout_{index}"
    case = dict(
        id=case_id,
        covers=["changed_page"],
        inputs={},
        fixture_html="",
        expected=example["expected"],
    )
    directory.mkdir(mode=0o700)
    for name, content in (("candidate.json", approved["workflow"]), ("case.json", case)):
        with (directory / name).open("x", encoding="utf-8") as f:
            json.dump(content, f, ensure_ascii=False, indent=2)
            f.write("\n")


def run_repair(library, args):
    action = args.repair_action
    if action == "inspect":
        result = service.inspect_failure(library, args.trace, layout_confirmed=args.confirm_layout)
        if args.export:
            _export(library, result, args.export)
        return result
    if action == "propose":
        return service.propose(
            library,
            args.trace,
            args.candidate,
            args.regression,
            revision=args.revision,
            confirm=args.confirm_layout,
            attempt_limit=args.attempt_limit,
            max_seconds=args.max_seconds,
        )
    if action == "review":
        return service.review(library, args.tool_id, args.version)
    if action == "cancel":
        return service.cancel(library, args.tool_id, args.version, revision=args.revision)
    return asyncio.run(
        service.test_repair(
            library,
            args.tool_id,
            args.version,
            revision=args.revision,
            plan_sha256=args.plan_sha256,
            approved_plan=args.approve_plan,
        )
    )
