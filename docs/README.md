# Connect an MCP client

[Quickstart](../README.md#quickstart) · [Create a tool](AUTHORING.md) ·
[Write YAML](WORKFLOWS.md) · [Test and publish](TOOL_LIBRARY.md)

Run commands from the cloned repository after [setup](../README.md#quickstart).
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
