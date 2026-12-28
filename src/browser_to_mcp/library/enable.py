"""Run the normal review, evaluation and local publication steps for a pinned workflow."""

import asyncio
import json
import sys
from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory

from browser_to_mcp import listing_reads
from browser_to_mcp.evaluation.service import digest, evaluate, prepare_evaluation

from .store import Library, LibraryError


def add_enable_parser(commands):
    parser = commands.add_parser(
        "enable", help="Test a reviewed workflow and publish locally only if all checks pass."
    )
    parser.add_argument("candidate", type=Path)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--candidate-sha256", required=True)
    parser.add_argument("--suite-sha256", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Show the review without browsing.")
    mode.add_argument(
        "--approve",
        action="store_true",
        help="Approve the reviewed files for local publication conditional on passing tests.",
    )


def _confirm(question: str) -> None:
    print(f"{question} [y/N] ", end="", file=sys.stderr, flush=True)
    if sys.stdin.readline().strip().lower() not in {"y", "yes"}:
        raise LibraryError("Cancelled. No tool was published.")


def _matching_version(library: Library, name: str, candidate_hash: str, plan_hash: str):
    for tool in library.list():
        if tool["name"] != name:
            continue
        review = library.review(tool["id"], tool["latest"])
        version = review["version"]
        current = review["tool"]
        matches = version["sha"] == candidate_hash
        if matches and current["live"] is None and version["state"] == "draft":
            return review
        if matches and current["live"] == version["version"] and version["state"] == "published":
            # Verify stored evidence and approval just as server startup does.
            library.published()
            report = json.loads(review["evidence"]["report.json"])
            if report["suite_sha256"] == plan_hash:
                return review
        raise LibraryError(
            f"'{name}' already exists with a different version, plan or state. "
            "Review it in the dashboard. Nothing was replaced."
        )
    return None


def _publish(library, existing, candidate, evidence, args):
    review = existing or library.import_draft(candidate, origin="Reviewed workflow activation")
    tool = review["tool"]["id"]
    version = review["version"]["version"]
    tested = library.attach_tests(tool, version, evidence, args.suite_sha256)
    if tested["version"]["state"] != "tested":
        raise LibraryError("Evidence did not verify. The tool remains unpublished.")
    return library.activate(
        tool,
        version,
        revision=tested["tool"]["revision"],
        candidate_sha256=args.candidate_sha256,
        approve=True,
    )


def enable(args: Namespace) -> dict:
    loaded, _, suite, source, plan = prepare_evaluation(
        args.candidate, args.plan, args.suite_sha256
    )
    if digest(source) != args.candidate_sha256:
        raise LibraryError("Workflow changed since review. Check its SHA-256 before continuing.")

    workflow = loaded.workflow
    preview = {
        "tool": workflow.name,
        "domains": workflow.permissions.allowed_domains,
        "inputs": list(workflow.inputs),
        "outputs": list(workflow.outputs),
        "workflow": str(args.candidate.absolute()),
        "candidate_sha256": args.candidate_sha256,
        "plan": str(args.plan.absolute()),
        "suite_sha256": args.suite_sha256,
        "checks": [case.id for case in suite.cases],
        "library": str(args.directory.absolute()),
    }
    if workflow.permissions.static_only:
        preview["static_only"] = True
    if workflow.permissions.read_profile:
        preview["read_profile"] = listing_reads.describe(
            workflow.permissions.read_profile, workflow.steps[0].url
        )
    if workflow.permissions.feed_only:
        preview["feed_only"] = True
    if workflow.http_listing:
        preview["http"] = workflow.http.model_dump()
        preview["outputs"] = workflow.model_dump()["outputs"]
    if workflow.permissions.frame_reads:
        preview["frame_reads"] = [r.model_dump() for r in workflow.permissions.frame_reads]
    if workflow.permissions.resource_hosts:
        preview["resource_hosts"] = [r.model_dump() for r in workflow.permissions.resource_hosts]
    if workflow.details:
        preview["details"] = workflow.details.model_dump(exclude_none=True)
    if args.dry_run:
        return {"status": "preview", **preview}
    if not args.approve:
        if not sys.stdin.isatty():
            raise LibraryError(
                "Review with --dry-run first. Use --approve for a noninteractive run."
            )
        print(json.dumps(preview, indent=2), file=sys.stderr)
        _confirm("Have you reviewed the workflow and plan and permitted the browser checks?")

    library = Library(args.directory)
    existing = _matching_version(library, workflow.name, args.candidate_sha256, args.suite_sha256)
    if existing and existing["version"]["state"] == "published":
        return {
            "status": "already_enabled",
            "tool": workflow.name,
            "version": existing["tool"]["live"],
        }

    # Use the exact bytes reviewed above, even if the caller edits either file mid-run.
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        candidate = root / "workflow.yaml"
        suite_path = root / "plan.json"
        evidence = root / "evidence"
        candidate.write_bytes(source)
        suite_path.write_bytes(plan)
        print(f"Running {len(suite.cases)} checks for {workflow.name}…", file=sys.stderr)
        report = asyncio.run(evaluate(candidate, suite_path, evidence, args.suite_sha256))
        if not report.eligible:
            failed = [item.case_id for item in report.observations if item.status != "passed"]
            raise LibraryError(
                f"Checks failed for {workflow.name} ({', '.join(failed)}). "
                "Check browser startup and site changes. Nothing was published."
            )
        if not args.approve:
            print((evidence / "report.md").read_text(), file=sys.stderr)
            _confirm(f"Publish '{workflow.name}' to this local library?")
        published = _publish(library, existing, candidate, evidence, args)

    return {
        "status": "enabled",
        "tool": workflow.name,
        "version": published["version"]["version"],
        "checks": preview["checks"],
        "next": "Restart your MCP client to load this tool.",
    }
