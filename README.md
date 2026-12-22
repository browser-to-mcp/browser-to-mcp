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
structured results. Each call uses a fresh Chromium session. Replay needs no
language model or API key.

## Demos

Both demos run the same [clothing workflow](examples/catalog/clothing.yaml)
on Listly’s practice store. The recordings play at 2× speed.

**Dashboard · 24 seconds**

Spot a partial result, raise the page limit and verify all 100 products across 10 pages.

https://github.com/user-attachments/assets/c0c55f1d-30f5-4b80-9daa-409ab4febfe7

**Terminal · 21 seconds**

Call the tool over MCP, then use [this jq filter](examples/catalog/gifts.jq)
to export the six products under $50 to CSV.

https://github.com/user-attachments/assets/7b9c04f5-74e2-4b8e-95f2-fff2781e19da

## Quickstart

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
