<h1 align="center">Browser to MCP</h1>

<p align="center"><strong>Turn a browser task into a reusable tool for your AI assistant.</strong></p>

<p align="center">
  <a href="https://github.com/browser-to-mcp/browser-to-mcp/actions/workflows/test.yml"><img alt="Tests" src="https://github.com/browser-to-mcp/browser-to-mcp/actions/workflows/test.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/browser-to-mcp/browser-to-mcp/actions/workflows/lint.yml"><img alt="Lint" src="https://github.com/browser-to-mcp/browser-to-mcp/actions/workflows/lint.yml/badge.svg?branch=main"></a>
  <a href="pyproject.toml"><img alt="Python 3.11 or newer" src="https://img.shields.io/badge/python-3.11%2B-3776ab"></a>
  <a href="LICENSE"><img alt="Apache License 2.0" src="https://img.shields.io/badge/license-Apache%202.0-16866a"></a>
</p>

<p align="center">
  <a href="#quickstart">Quickstart</a> ·
  <a href="#demos">Demos</a> ·
  <a href="docs/AUTHORING.md">Create a tool</a> ·
  <a href="docs/README.md">Documentation</a> ·
  <a href="CONTRIBUTING.md">Contribute</a>
</p>

Record a public lookup or write a YAML workflow. Your assistant can call it
through the [Model Context Protocol](https://modelcontextprotocol.io/) and get
structured results. Browser runs use a fresh Chromium session. For a single
item, you can [try a public JSON endpoint first](docs/WORKFLOWS.md#try-http-first)
and skip Chromium when the answer passes validation. Replay needs no
language model or API key.

## Demos

Both demos run the same [clothing workflow](examples/catalog/clothing.yaml)
on Listly’s practice store.

In the dashboard, spot a partial result, raise the page limit and verify all
100 products across 10 pages.

https://github.com/user-attachments/assets/c0c55f1d-30f5-4b80-9daa-409ab4febfe7

In the terminal, call the tool over MCP and use [this jq filter](examples/catalog/gifts.jq)
to export the six products under $50 to CSV.

https://github.com/user-attachments/assets/7b9c04f5-74e2-4b8e-95f2-fff2781e19da

## Quickstart

### npm

Use Node.js 22 or newer on macOS or Linux (glibc), on x64 or arm64.
Preview the five read-only starters with `npx browser-to-mcp templates`,
or install the CLI and run it in your project folder.

```bash
npm install -g browser-to-mcp
browser-to-mcp init
browser-to-mcp doctor
browser-to-mcp connect codex
```

Restart Codex. The jobs server runs its worker automatically. For a one-off
read, include the URL and ask “Find the first 20 distinct job titles in
display order. Save nothing.” [Temporary reads](docs/AUTHORING.md#temporary-reads)
can load dynamic listings and collect additional batches within the existing
read permissions. Omit the number to read just the first batch.

To reuse a search later, ask to keep a local draft. Open
`browser-to-mcp ui` in the same project and [review the saved version](docs/AUTHORING.md#approve-a-tool-on-this-computer).
Check the websites and limits, provide independent answers, then publish
the tested version locally if you approve it. Restart the MCP client.

For a search you already approved, ask “Use my saved search for this page
and get the first 20 titles and links, one per link.” The library server can
[find the workflow by task](docs/TOOL_LIBRARY.md#find-a-saved-listing-by-task)
and get fresh results without rebuilding it. Include the exact page and the
fields you want. For [detail pages](docs/TOOL_LIBRARY.md#find-a-tool-that-opens-detail-pages)
or [pagination](docs/TOOL_LIBRARY.md#find-a-tool-that-follows-more-pages),
include the approved visit or page limits. Ask for a lookup only to check
for a match offline. A missing match never starts a paid run.

To upgrade, run `npm install -g browser-to-mcp@latest`, then **fully quit and
reopen Codex**. The global install script migrates recognized older Codex
connections automatically. If install scripts are disabled or the installer
reports a conflict, follow the [upgrade guide](docs/README.md#upgrading-the-cli).

For the optional dashboard, run `browser-to-mcp ui` and open its private URL.
First use downloads missing
dependencies and checks sandboxed Chromium. Setup keeps existing files and
leaves starter tools unpublished. If the browser download returns HTTP 403,
[use a compatible Playwright cache or an approved mirror](docs/README.md#chromium-setup).

To try the clothing catalog, run this in the same folder and approve the
checks after reviewing the workflow.

```bash
browser-to-mcp templates enable clothing
```

Restart Codex and ask it to call `practice_clothing` with `max_pages=10`
and report the product count and pages read. See the
[connection guide](docs/README.md) for other MCP clients.

### Python demo

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and Git.
Run the local demo with Python 3.11 or newer.

```bash
git clone https://github.com/browser-to-mcp/browser-to-mcp.git
cd browser-to-mcp
uv sync --locked --all-groups --python 3.11
uv run playwright install chromium
uv run python -m examples.local_demo
```

You should see **three notebooks from two pages**. The demo removes the repeated
green notebook, saves a trace and closes its local site and MCP server.

## Next steps

- [Connect an MCP client](docs/README.md) and try Hacker News or Wikipedia.
- [Create a tool](docs/AUTHORING.md) from a recording or a written task.
- [Write a workflow](docs/WORKFLOWS.md) with typed outputs and pagination.
- [Test and publish](docs/TOOL_LIBRARY.md) a version in your local library.

**Read-only alpha.** Use public, non-sensitive pages you have permission to
automate. Login, writes and challenge bypass are unsupported.
[Review the safety limits](SECURITY.md#browser-access) before recording.

[Report an issue](https://github.com/browser-to-mcp/browser-to-mcp/issues/new/choose) · [Contribute](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [Apache 2.0](LICENSE)
