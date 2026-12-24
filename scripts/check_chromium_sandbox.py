"""Check the same sandboxed Chromium startup path as the dashboard and CLI."""

import argparse
import asyncio
import sys

from browser_to_mcp.chromium import ChromiumLaunchError, check_chromium

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true", help="Check the desktop Chromium build.")
    options = parser.parse_args()
    try:
        asyncio.run(check_chromium(channel="chromium" if options.full else None))
    except ChromiumLaunchError as error:
        print(f"{error.code} — {error}", file=sys.stderr)
        # Only a missing executable should trigger the npm installer's download.
        raise SystemExit(3 if error.code == "chromium_missing" else 1) from None
