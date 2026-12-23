# Connect an MCP client

[Quickstart](../README.md#quickstart) · [Create a tool](AUTHORING.md) ·
[Write YAML](WORKFLOWS.md) · [Test and publish](TOOL_LIBRARY.md)

## npm and Codex

After [installing the CLI](../README.md#npm), run these in
the same folder as the dashboard. The preview prints the paths before any
Codex changes.

```bash
browser-to-mcp connect codex --dry-run
browser-to-mcp connect codex
```

Restart Codex. This adds two servers to the active Codex profile across
projects. `browser-to-mcp-jobs` lets the assistant help [build drafts](AUTHORING.md#describe-a-task)
while the dashboard runs. `browser-to-mcp` exposes [approved versions](TOOL_LIBRARY.md)
only. For a fresh connection to just the latter, add `--only library`.
An empty published tool list is expected on a new installation.

The configuration pins absolute runtime and project paths. To switch projects
or upgrade the engine, review the existing registrations with `codex mcp list`.
Remove the old entries with `codex mcp remove browser-to-mcp` and
`codex mcp remove browser-to-mcp-jobs` before reconnecting.

### Try a starter

To list the starters without a global install, run `npx browser-to-mcp templates`.
With the CLI installed globally, preview and activate the clothing catalog
from the same folder you used for `connect codex`.

```bash
browser-to-mcp templates
browser-to-mcp templates enable clothing --dry-run
browser-to-mcp templates enable clothing
```

Review the workflow, allowed hosts and test plan printed by the preview.
The interactive command asks before checking live pages and again before
publishing to your local library. For automation, `--approve` gives both
approvals in advance for the reviewed files. Failed checks block publication.

Restart Codex, then ask it to **call `practice_clothing` through MCP with
`max_pages=10` and report product count, pages read and completeness**.
The practice catalog has 100 products across 10 pages. Live data can change.

`books`, `clothing` and `laptops` have bundled independent test plans.
Activation always uses the packaged YAML. For search templates or your own
edits, use `browser-to-mcp replay` or [test and publish a draft](TOOL_LIBRARY.md).
Keep the project's `.browser-to-mcp-*` folders and `traces/` out of Git.

### Setup troubleshooting

Setup needs internet access, `tar` and a non-root account. The CLI verifies
the pinned uv download from Astral, uses Python 3.11 if available and fetches
it otherwise. Set `BROWSER_TO_MCP_UV` to a trusted uv executable to skip the
download. Runtimes live under `~/.browser-to-mcp` by default. To override
this, use an absolute private directory with mode 0700 in `BROWSER_TO_MCP_HOME`.
Run `browser-to-mcp doctor` from the failing environment to open a blank
sandboxed tab without visiting a site. If Chromium is missing, rerun
`browser-to-mcp init`. For permission failures, check the terminal or agent's
browser launch permissions. On Linux, check Playwright system libraries
and user namespace support. Leave Chromium sandboxing enabled.

## Python checkout

Run the remaining commands from the cloned repository after [setup](../README.md#python-demo).
The default [workflows](../workflows/) search live websites.
`hn_search` returns visible Hacker News results and `wikipedia_search`
returns article or search text. Both require a non-empty `query`. Live calls
can fail if a site redirects or changes its layout.

## Try a call

The included client starts and stops a local server. This example visits Hacker News.

```bash
uv run python examples/mcp_demo.py --input query=python --trace-dir traces
```

Look for `call.outputs.results` and `call.trace_path`. For a fully local example,
run `uv run python -m examples.local_demo` instead.

## Client configuration

For a client that supports STDIO and `cwd`, replace the path below with the
absolute path to your checkout. Restart the client and ask it to call
`wikipedia_search` with `{"query":"Python"}`.

```json
{
  "mcpServers": {
    "browser-to-mcp": {
      "command": "uv",
      "args": ["run", "browser-to-mcp", "server", "--workflow-dir", "workflows"],
      "cwd": "/absolute/path/to/browser-to-mcp"
    }
  }
}
```

The client launches this command itself.

```bash
uv run browser-to-mcp server --workflow-dir workflows
```

The directory server loads **every workflow in the folder** at startup.
Review all YAML files first. One invalid or duplicate tool blocks startup.
For approved versions only, use the [library server](TOOL_LIBRARY.md).

## Troubleshooting

- **Missing Python or Chromium** — Run `uv python install 3.11` and repeat
  setup. On Linux, use a non-root account with Chromium sandbox support.
  Check startup with `uv run python scripts/check_chromium_sandbox.py`.
- **Silent server** — STDIO waits for a client. Restart the server after changing workflows.
- **Failed call** — Validate the YAML and inspect the plan before running the browser.

```bash
uv run browser-to-mcp validate workflows/hn_search.yaml
uv run browser-to-mcp dry-run workflows/hn_search.yaml
uv run browser-to-mcp replay workflows/hn_search.yaml --input query=python
```

Try `--input query=` to see a deliberate failure. The CLI exits with code 2
and reports `"category": "input"` and `"path": "inputs.query"` before opening Chromium.
For browser errors, inspect the step and category in the saved trace. Keep
[diagnostic files private](../SECURITY.md).
