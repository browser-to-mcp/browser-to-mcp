"""Review changes offline. Only the local terminal can change a profile."""

import json
import sys
from dataclasses import asdict
from difflib import unified_diff
from pathlib import Path

from browser_to_mcp import listing_reads

from . import registry
from .profiles import decode


def add_parser(commands):
    parser = commands.add_parser("profiles", help="Review public listing permissions offline.")
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("review", "approve", "remove"):
        sub = commands.add_parser(action)
        sub.add_argument("file", type=Path)
        if action != "review":
            sub.add_argument("--key", required=True, help="Exact key printed by review.")


def _lines(rule):
    return json.dumps(asdict(rule), indent=2, sort_keys=True).splitlines() if rule else []


def _confirm():
    return (
        sys.stdin.isatty()
        and sys.stdout.isatty()
        and input("I reviewed this change and verified the public read-only operations. Type yes: ")
        == "yes"
    )


def run(args):
    try:
        data = registry.read(args.file)
        rule = decode(data)
        current = listing_reads.lookup(rule.page)
        after = rule
        if args.action == "remove":
            after = next((r for r in listing_reads.PROFILES if r.page == rule.page), None)
        for line in unified_diff(_lines(current), _lines(after), "active", "proposed", lineterm=""):
            print(line)
        print("Profile key", rule.key)
        if args.action == "review":
            return 0
        if args.key != rule.key or not _confirm():
            raise ValueError
        if args.action == "remove":
            registry.remove(rule.page, args.key)
        else:
            registry.approve(data, args.key)
        print("Profile updated. Workflows with a different key require a new review.")
        return 0
    except (OSError, EOFError, ValueError, TypeError, RecursionError, OverflowError):
        print(
            "No change. Check the public profile, private storage and review key. "
            "Changes require confirmation in a local terminal.",
            file=sys.stderr,
        )
        return 2
