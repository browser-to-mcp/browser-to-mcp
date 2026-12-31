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

[CI](.github/workflows/test.yml) runs only the example checks in the Test
workflow for PRs limited to the [documentation allowlist](scripts/ci_matrix.py).
The root README ships with npm, so changing it runs the full suite. Mixed or
unknown changes and pushes to `main` run all eight Python groups, the npm package
check and the clean Debian install. The final Pytest check rejects unexpected
skips. Lint and reference workflow validation run on both paths.

New builder files run in the builder group by default. Longer retrieval and
creation tests run in the retrieval and journey groups. Paging has its own
group. New top-level test directories run in core.

To rebalance tests, compare the JUnit times in several recent
`browser-to-mcp-test-evidence-<group>` artifacts (retained for 14 days).
Keep each measured journey together. Compare the combined test IDs from
`uv run pytest --collect-only -q` for the groups with an unfiltered collection.
Check both elapsed time and the sum of job durations. Keep the
[verified catalog fixtures](tests/fixtures/catalogs/) intact. See the
[archived pilot notes and reports](https://github.com/browser-to-mcp/browser-to-mcp/tree/ae4b092fc31408f4ead30b6411b838774e03d27f/docs)
for earlier measurements.

### npm CLI

After Test, Lint and Workflow contract pass on the same `main` revision,
[Stage npm release](.github/workflows/npm-release.yml) checks for changed
package inputs. It picks the next alpha above any published or reserved
number, using the checked-in version as a minimum. The runner updates its
own workspace and lockfile. It never pushes version changes to `main`.

The `npm` environment is limited to `main`. Its npm trusted publisher can
only stage a package. Review the provenance, version and checksum in
[npm Staged Packages](https://docs.npmjs.com/staged-publishing/) and approve
the intended candidate with 2FA. Reject older pending candidates first.
Approval updates `latest` while the project is in alpha. Automatic staging
stops if `latest` changes release series.

After approval, run `git fetch origin --tags` and
`npm run verify:latest -- 0.0.1-alpha.34` with the version you approved.
This downloads the public `latest` with an empty cache and checks the package
and SHA-512 against the staged tag before installing it in a temporary folder.
It checks the CLI version and the five starter names with install scripts off.
Use the package tests for browser calls and upgrades. If the versions differ,
check the npm approval and registry status before attempting a new release.

The annotated `npm-v<version>` tag reserves a build number. To reproduce
an approved version, check out its tag in a clean directory and run `npm ci`.
If the tag is newer than the workspace version, run
`npm run version:cli -- <version>` with the number from the tag.
Run `npm run pack:cli` and `npm run verify:cli` to compare the archive with npm.

### Python

Before a release, review [#66](https://github.com/browser-to-mcp/browser-to-mcp/issues/66)
for outstanding user, model and cost checks. Update the changelog, package
version and lockfile. Run the full suite, `uv run python scripts/readiness_report.py --runs 10`
and `uv build`. Inspect both packages and test the wheel in a clean environment.
Pushing a `v*` tag triggers a [public GitHub pre-release](.github/workflows/release.yml)
with the wheel and source distribution. The workflow skips PyPI.
