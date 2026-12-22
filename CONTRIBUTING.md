# Contributing to Browser to MCP

Thanks for trying the project. A confusing prompt, a page that returns the wrong
price, or a small reproducible bug makes a useful first contribution.
Please follow the [code of conduct](CODE_OF_CONDUCT.md).

## Pick a starting point

- **Trying it for the first time?** Follow the [local walkthrough](docs/ONBOARDING_CHECK.md).
  Tell us which step was unclear, what you expected, and whether you had to edit a selector.
- **Found a bug?** Search [existing issues](https://github.com/browser-to-mcp/browser-to-mcp/issues)
  first. Include the smallest reproduction you can make with invented data.
- **Have a feature in mind?** [Describe the task](https://github.com/browser-to-mcp/browser-to-mcp/issues/new/choose)
  and how often you do it. Discuss changes to permissions or workflow syntax
  before investing in a large patch.
- **Found a vulnerability?** Follow [SECURITY.md](SECURITY.md) privately.
  Keep sensitive details out of issues and pull requests.

## Set up a checkout

Fork the repository on GitHub, clone your fork, and create a branch. Replace
`YOUR-USERNAME` with your GitHub handle. The examples use [uv](https://docs.astral.sh/uv/)
and Python 3.11. The job worker and dashboard require macOS or Linux.

```bash
git clone https://github.com/YOUR-USERNAME/browser-to-mcp.git
cd browser-to-mcp
git switch -c improve-catalog-example
uv sync --locked --all-groups --python 3.11
uv run playwright install chromium
uv run python -m examples.local_demo
```

The demo should return three notebooks. See [setup help](docs/DEMO.md#troubleshooting)
if Chromium fails to launch.

## Find the code

| Area | Implementation | Tests |
| --- | --- | --- |
| YAML, permissions, and typed tool schemas | [Loader](src/browser_to_mcp/loader.py), [validation](src/browser_to_mcp/validation.py), [compiler](src/browser_to_mcp/compiler.py) | [Loader](tests/test_loader.py), [compiler](tests/test_compiler.py) |
| Browser and MCP execution | [Replay](src/browser_to_mcp/replay.py), [browser policy](src/browser_to_mcp/browser_policy.py), [server](src/browser_to_mcp/server.py) | [Policy](tests/test_browser_policy.py), [MCP](tests/test_mcp_protocol.py) |
| Recording and field selection | [Recorder](src/browser_to_mcp/recorder/), [authoring](src/browser_to_mcp/authoring/) | [Recording](tests/recorder/), [authoring](tests/authoring/) |
| Draft creation and review | [Builder](src/browser_to_mcp/builder/), [jobs](src/browser_to_mcp/jobs/), [evaluation](src/browser_to_mcp/evaluation/) | [Builder](tests/builder/), [jobs](tests/jobs/), [evaluation](tests/evaluation/) |
| Local dashboard and tool versions | [Interface](src/browser_to_mcp/interface/), [library](src/browser_to_mcp/library/) | [Interface](tests/interface/), [library](tests/library/) |

## Check your change

For a quick check, run the tests closest to the change. For example, the
following tests exercise the setup instructions and the local MCP demo.

```bash
uv run pytest tests/test_demo_docs.py tests/test_local_demo.py -q
```

For changes to code or packaging, run the same core checks used by CI.

```bash
uv run ruff check .
uv run pytest
uv run browser-to-mcp validate workflows/hn_search.yaml
uv build
```

Browser tests use local fixtures and real Chromium. They require no public site
or provider key. Add a regression test for behavior changes. For extraction fixes,
cover the intended result and a broken page, such as a missing price. Use the
[practice catalog](tests/paging/paging_site.py) as an example.

Keep workflows read-only. Preserve explicit domains, timeouts, retries and
success checks. Changes involving accounts, writes, payments, uploads or
messages need separate design and security review.

## Read the CI results

For PRs that only change Markdown files directly in the repository root or
`docs/`, CI checks the documented commands, client configuration and output
examples without installing Chromium. Changes to code, workflows, test fixtures,
or saved evidence run the full suite. Pushes to `main` always run the full suite.

The [test workflow](.github/workflows/test.yml) runs six groups in parallel.
The **Pytest** check requires every selected group to pass. Open the individual
group for its ten slowest tests and its `browser-to-mcp-test-evidence-<group>`
artifact. The [test plan](scripts/ci_matrix.py) assigns new test directories to
`core` by default. Pushing an update cancels older test runs for the same PR.

## Open a pull request

Push your branch to your fork and open a pull request against `main`. Explain
the user-visible change, list the checks you ran and mention any checks you
couldn't run. Include a short example or a sanitized screenshot for UI changes.
Review the diff for recordings, credentials, traces and local paths before
submitting. A small patch focused on one problem is easier to review.
