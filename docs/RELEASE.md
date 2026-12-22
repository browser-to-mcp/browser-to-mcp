# Release checklist

The repository is public and the current package is an alpha.
[Release](../.github/workflows/release.yml) runs on tags beginning with `v`.
A successful run creates a **public GitHub pre-release** with the source
distribution and wheel. The workflow does not upload packages to PyPI.

## Before tagging

1. Review the [release checks](RELEASE_CHECKS.md), including the outstanding
   live-site and user requirements in [#66](https://github.com/browser-to-mcp/browser-to-mcp/issues/66).
   Keep controlled tests, live observations, and feedback separate.
2. Update the [changelog](../CHANGELOG.md). Set the intended PEP 440 version
   in `pyproject.toml`, refresh `uv.lock`, and review the diff.
3. Follow [the demo](DEMO.md) in a clean checkout. Verify that the [README](../README.md),
   [security policy](../SECURITY.md), and [contribution guide](../CONTRIBUTING.md)
   match the version being released.
4. Run the checks from the repository root.

   ```bash
   uv run python -m examples.local_demo
   uv run pytest
   uv run ruff check .
   uv run python scripts/readiness_report.py --runs 10
   uv build
   ```

5. Inspect both artifacts in `dist/`. Check the version, license, CLI entry
   point, and bundled browser assets. Review any included examples, traces,
   screenshots, and reports for private information. Test the wheel in a clean
   environment.

## Publishing a pre-release

Once the checks pass, tag the reviewed commit with `v` followed by the package
version. Pushing that tag starts publication. Follow the
[release run](https://github.com/browser-to-mcp/browser-to-mcp/actions/workflows/release.yml)
and check the [published files and notes](https://github.com/browser-to-mcp/browser-to-mcp/releases).
A failed readiness check blocks the upload.
