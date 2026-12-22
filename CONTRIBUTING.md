# Contributing to Browser to MCP

Check [open issues](https://github.com/browser-to-mcp/browser-to-mcp/issues)
or describe a task you want to automate. Discuss changes to permissions or
workflow syntax first. Follow the [code of conduct](CODE_OF_CONDUCT.md) and
[report vulnerabilities privately](SECURITY.md).

## Make a change

Fork the repository, clone your fork and create a branch. Follow the
[quickstart](README.md#quickstart) from `uv sync` onward. For Chromium startup
issues, see [troubleshooting](docs/README.md#troubleshooting).

Keep changes focused. Add a regression test for behavior changes. Use local
pages and invented data. For extraction fixes, cover the intended result and
a broken page, such as a missing price.

```bash
uv run ruff check .
uv run pytest tests/test_demo_docs.py tests/test_local_demo.py -q
uv run pytest
```

The full suite runs real Chromium locally without provider keys. Open a pull
request against `main` with the user-visible change and test results. Check
the diff for credentials, dashboard URLs and private recordings.

## Checks and releases

[CI](.github/workflows/test.yml) checks examples without Chromium for PRs
limited to Markdown directly in the root or `docs/`. Other changes and pushes
to `main` run six groups in parallel. Each group saves
`browser-to-mcp-test-evidence-<group>` for 14 days. Keep the
[verified catalog fixtures](tests/fixtures/catalogs/) intact. See the
[archived pilot notes and reports](https://github.com/browser-to-mcp/browser-to-mcp/tree/ae4b092fc31408f4ead30b6411b838774e03d27f/docs)
for earlier measurements.

Before a release, review [#66](https://github.com/browser-to-mcp/browser-to-mcp/issues/66)
for outstanding user, model and cost checks. Update the changelog, package
version and lockfile. Run the full suite, `uv run python scripts/readiness_report.py --runs 10`
and `uv build`. Inspect both packages and test the wheel in a clean environment.
Pushing a `v*` tag triggers a [public GitHub pre-release](.github/workflows/release.yml)
with the wheel and source distribution. The workflow skips PyPI.
