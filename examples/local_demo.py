"""Run the two-page catalog through local MCP with no external website or model."""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from examples.mcp_demo import ROOT, run_demo
from tests.paging.paging_site import contract, serve, write_contract


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace-dir", type=Path, default=ROOT / "traces")
    args = parser.parse_args()

    # Generate the practice workflow for this run's loopback port. Never load
    # other YAML files from the checkout or leave a dead URL in workflows/.
    with serve() as site, TemporaryDirectory() as directory:
        workflow_dir = Path(directory)
        loaded = write_contract(workflow_dir / "catalog.yaml", contract(site.base))
        result = asyncio.run(
            run_demo(
                tool_name=loaded.workflow.name,
                input_pairs=["case=full"],
                workflow_dir=workflow_dir,
                trace_dir=args.trace_dir,
                timeout_seconds=30,
            )
        )
    print(json.dumps(result["call"], indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
