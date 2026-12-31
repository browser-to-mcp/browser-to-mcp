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
projects. `browser-to-mcp-jobs` handles [drafts and temporary reads](AUTHORING.md#temporary-reads).
The server runs submitted phases on demand. You can close the dashboard.
`browser-to-mcp` exposes [approved versions](TOOL_LIBRARY.md)
only. For a fresh connection to just the latter, add `--only library`.
An empty published tool list is expected on a new installation.

If a task fails at `launch_browser`, no page has loaded. Run
`browser-to-mcp doctor` from a normal terminal to check a blank tab. If that
works but an agent shell fails, confirm that `codex mcp get browser-to-mcp-jobs`
shows `--managed` and use the connected MCP tools directly. A policy that
restricts the MCP server itself still applies. Keep the browser sandbox enabled.

### Upgrading the CLI

Run `npm install -g browser-to-mcp@latest` from any folder. **Fully quit and
reopen Codex** once npm finishes. Running sessions keep their existing servers.

With install scripts enabled, the global installer checks the active Codex
profile for existing Browser to MCP entries. It can prepare the Python runtime
and use the Codex CLI to switch recognized older connections to the npm launcher.
It keeps the existing jobs, library, trace and browser cache paths. It never
registers a missing server. Fresh installs still use `browser-to-mcp connect codex`.

Managed connections follow later upgrades at the same Node and npm paths.
You don't need to rerun `init` or republish workflows. Interactive terminals
show a restart reminder. Silent or headless installs can hide it.

**If migration was skipped or failed**, run `browser-to-mcp connect codex --check`
in the original project folder with the original directory flags and browser
cache settings. This also works if you used `--ignore-scripts` or npm blocked
install scripts. For `current`, restart Codex. For `migrate`, preview the
change below. For custom locations, pass
`--jobs-directory`, `--library-directory` or `--trace-dir` on both commands.

```bash
browser-to-mcp connect codex --migrate --dry-run
# After reviewing the changes
browser-to-mcp connect codex --migrate
```

The preview compares the installed CLI with each registered runtime and
shows the `before` and `desired` commands for eligible changes. Restart
Codex after migration. Use `browser-to-mcp connect codex --check` to see
what the next session will launch.

The CLI, the configured launcher and the running MCP server can differ.
Check the following in order.

1. Run `browser-to-mcp --version` in a terminal.
2. Run `browser-to-mcp connect codex --check` from the original folder.
   `launcher_mismatch` flags a different launcher. `runtime_home_mismatch`
   flags a different runtime directory setting. For a custom npm connection,
   the check leaves an unknown version as `null` and never runs that command.
   Review the registration locally before changing anything.
3. Fully restart the client. In a client that shows the MCP initialization
   response, compare `serverInfo.version` for **both** servers with the expected
   npm version. Managed engines with this reporting feature identify the
   version actually running, including an older engine selected after setup
   failed. Earlier builds can report the MCP SDK's version instead. Check
   the launcher's startup warning and active runtime before trusting that value.

Keep local paths and raw configuration private when reporting version problems.

- `current` means the server already uses the requested launcher.
- `migrate` switches a recognized older entry. Migration leaves `absent`
  servers alone. Regular setup can `add` them.
- A `conflict` stops both changes. Inspect `codex mcp get <name>` and the
  server's section in your Codex `config.toml` locally.
  Check for a different project, a missing installation, a disabled server or
  custom settings. An old path alone cannot prove ownership. Keep custom
  settings and use `--dry-run` without `--migrate` to see the
  launcher paths if you maintain the entries yourself.

If runtime setup fails during an upgrade, the servers warn on stderr and
use the last working managed runtime when available. Restart to retry.
The CLI keeps a rollback copy and removes older, unchanged copies from
its own installation only after their sessions exit. It leaves legacy
directories, browser caches and project data alone.

For an optional update notice, run
`BROWSER_TO_MCP_UPDATE_CHECK=1 browser-to-mcp --help` in a terminal.
This checks the public npm registry only for top-level interactive help.
It stays silent offline and never installs an update.

### Try a starter

[Choose who can use a workflow](TOOL_LIBRARY.md#choose-who-can-use-a-workflow)
before saving, activating or contributing a copy.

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

### Chromium setup

`chromium_download` with **HTTP 403** means the browser download was denied
before the workflow reached your site. Ask your administrator about CDN
access, `HTTPS_PROXY` or an approved [Playwright mirror](https://playwright.dev/python/docs/browsers#download-from-artifact-repository)
via `PLAYWRIGHT_DOWNLOAD_HOST`. Retry `browser-to-mcp init` after fixing access.

To reuse a [Playwright cache](https://playwright.dev/python/docs/browsers#managing-browser-binaries),
use the same OS, CPU architecture and Playwright browser revision. Point to
the trusted **parent directory** containing `chromium_headless_shell-<revision>`
(for example, `chromium_headless_shell-1228` for build v1228).
Linux normally uses `~/.cache/ms-playwright` and macOS uses
`~/Library/Caches/ms-playwright`. A system Chrome executable or a Mac cache
cannot supply a Linux headless shell. To prepare a cache on another Linux
machine with download access, run the same CLI version's `init` with the
variable set and transfer the cache to the worker.

```bash
export PLAYWRIGHT_BROWSERS_PATH=/absolute/path/to/ms-playwright
browser-to-mcp doctor
browser-to-mcp init
```

Run these as the worker's user. Keep the variable set for the dashboard,
workers and `connect codex`. Reconnect existing clients if the path changes.
`doctor` checks a blank sandboxed tab without downloading Chromium.
`chromium_missing` means Playwright could not find its build in that environment.
`init` reuses a working shell or installs it. Recording needs desktop Chromium,
which the CLI checks separately on first use.

For `chromium_dependencies`, install the [Playwright system libraries](https://playwright.dev/python/docs/browsers#install-system-dependencies).
For `chromium_sandbox`, use a non-root account and check that both the
Linux host and container allow user namespaces. Keep the sandbox enabled.
For `chromium_permissions`, check the worker's browser launch permissions.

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
