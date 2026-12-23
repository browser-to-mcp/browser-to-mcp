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

For CLI changes, use Node.js 22+ and run `npm ci`, `npm run format:check`,
`npm test` and `npm run test:pack` from the root. The last command installs
a real tarball in a temporary prefix and exercises the dashboard, Chromium
and both MCP servers. `npm run pack:cli` produces a local tarball containing
the compiled CLI, Python wheel, lockfile and reviewed starter workflows.
Edit sources in `packages/cli/src` and `src/browser_to_mcp`. Build output
and the package copies of the README and license are generated.

## Checks and releases

[CI](.github/workflows/test.yml) checks examples without Chromium for PRs
limited to Markdown directly in the root or `docs/`. Other changes and pushes
to `main` run the npm check alongside six Python groups. Each Python group saves
`browser-to-mcp-test-evidence-<group>` for 14 days. Keep the
[verified catalog fixtures](tests/fixtures/catalogs/) intact. See the
[archived pilot notes and reports](https://github.com/browser-to-mcp/browser-to-mcp/tree/ae4b092fc31408f4ead30b6411b838774e03d27f/docs)
for earlier measurements.

### npm CLI

The CLI uses SemVer independently of the Python wheel. From the repo root,
run `npm run version:cli -- prerelease --preid=alpha` for the next alpha or
`npm run version:cli -- patch` to graduate the current prerelease to stable.
This updates the workspace and lockfile together. Add a dated
`## npm <version> - YYYY-MM-DD` entry to the changelog and run the CLI checks.

Commit the source, run `npm run pack:cli` and inspect the resulting tarball
with `npm publish ./browser-to-mcp-<version>.tgz --dry-run --tag alpha`.
Publish the same file with `--access public` in place of `--dry-run`.
The first alpha bootstraps `latest`. Use `alpha` for subsequent previews and
`latest` for stable releases. Run `npm run verify:cli` on the original tarball,
then annotate the source commit with `npm-v<version>` and the reported integrity.
Use a new version for every correction.

### Python

Before a release, review [#66](https://github.com/browser-to-mcp/browser-to-mcp/issues/66)
for outstanding user, model and cost checks. Update the changelog, package
version and lockfile. Run the full suite, `uv run python scripts/readiness_report.py --runs 10`
and `uv build`. Inspect both packages and test the wheel in a clean environment.
Pushing a `v*` tag triggers a [public GitHub pre-release](.github/workflows/release.yml)
with the wheel and source distribution. The workflow skips PyPI.
