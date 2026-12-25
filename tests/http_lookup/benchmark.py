"""Compare identical local lookups. Run with uv run python tests/http_lookup/benchmark.py."""

import asyncio
import statistics
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from lookup_site import EXPECTED, catalog, check, contract, local_only, write

from browser_to_mcp import load_workflow
from browser_to_mcp.replay import replay_workflow


async def benchmark():
    modes = ("browser only", "HTTP complete", "HTTP missing price")
    samples = {mode: [] for mode in modes}
    starts = dict.fromkeys(modes, 0)
    with TemporaryDirectory() as directory, catalog() as site, local_only() as browser:
        raw = contract(site)
        lookup = load_workflow(write(Path(directory), raw))
        del raw["http"]
        baseline = load_workflow(write(Path(directory), raw))
        # Rotate order so the same method does not always run first.
        for round_number in range(3):
            for item, expected in EXPECTED.items():
                for mode in modes[round_number:] + modes[:round_number]:
                    site.incomplete = mode == "HTTP missing price"
                    workflow = baseline if mode == "browser only" else lookup
                    before = browser.await_count
                    start = perf_counter()
                    result = await replay_workflow(workflow, [f"item={item}"])
                    elapsed = perf_counter() - start
                    check(result.outputs, expected)
                    launches = browser.await_count - before
                    assert launches == int(mode != "HTTP complete")
                    samples[mode].append(elapsed)
                    starts[mode] += launches
    print("Mode | Correct | Chromium launches | Median seconds | Total seconds")
    for mode, values in samples.items():
        print(
            f"{mode} | {len(values)}/{len(values)} | {starts[mode]} | "
            f"{statistics.median(values):.4f} | {sum(values):.4f}"
        )


if __name__ == "__main__":
    asyncio.run(benchmark())
