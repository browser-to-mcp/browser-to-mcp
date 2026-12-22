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
  <a href="#create-a-tool">Create a tool</a> ·
  <a href="docs/README.md">Documentation</a> ·
  <a href="CONTRIBUTING.md">Contribute</a>
</p>

![The local demo reads two catalog pages, removes a duplicate, and returns three products through MCP.](docs/assets/catalog-demo.svg)

If you keep opening the same website to look up a price or copy search results,
save the steps once. Browser to MCP runs them in a fresh Chromium session and returns
the fields you chose through the [Model Context Protocol (MCP)](https://modelcontextprotocol.io/).

**Local, read-only alpha.** You can inspect the YAML, restrict the allowed domains,
and test the results before sharing a tool with your assistant. Replay runs without
a language model. Website changes can still break a workflow.

## Quickstart

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and Git.
The project requires Python 3.11 or newer. This example selects Python 3.11.

```bash
git clone https://github.com/browser-to-mcp/browser-to-mcp.git
cd browser-to-mcp
uv sync --locked --all-groups --python 3.11
uv run playwright install chromium
uv run python -m examples.local_demo
```

The last command starts a practice website on your machine, calls
`collect_catalog` over a local MCP connection, then shuts both services down.
After installation the demo needs no external website, AI account, or API key.

Look for **three notebooks** in `outputs.products`. Green Notebook appears on
both pages and should appear only once in the result. The collection summary
in `outputs.collection` should read

```json
{"pages_read": 2, "complete": true, "stop_reason": "end"}
```

The returned `trace_path` points to a local JSON record of the run.
[Explore the demo and its failure cases](docs/PAGING.md#try-it-locally)
or [troubleshoot setup](docs/DEMO.md#troubleshooting).

## Connect your assistant

The [default workflows](workflows/) expose two tools that visit live websites.

| Tool | Input | Returns |
| --- | --- | --- |
| [`hn_search`](workflows/hn_search.yaml) | `{"query":"python"}` | Visible Hacker News results |
| [`wikipedia_search`](workflows/wikipedia_search.yaml) | `{"query":"python"}` | Visible article or search text |

Configure your MCP client to launch the following command from the repository root
over standard input and output. [Copy the client configuration](docs/DEMO.md#connect-an-mcp-client).

```bash
uv run browser-to-mcp server --workflow-dir workflows
```

A quiet terminal is expected while the server waits for a client.
To try a live call without setting up an assistant, use the included client.
It launches its own server.

```bash
uv run python examples/mcp_demo.py --input query=python
```

## Create a tool

| Start with | How it works |
| --- | --- |
| [A recording](docs/ONBOARDING_CHECK.md#a-walkthrough-without-an-external-website) | Demonstrate a read-only task, choose reusable inputs, then click the fields to return. |
| [A written task](docs/TASK_BUILDER.md) | Ask a connected assistant or configured model to draft a public lookup or listing. Review the proposed selectors and outputs. |
| [A YAML file](docs/WORKFLOWS.md) | Define domains, steps, typed fields and success checks yourself. Start with a [book catalog](examples/catalog/books.yaml). |

On macOS or Linux, run `uv run browser-to-mcp ui`, then open the
[local dashboard](docs/LOCAL_INTERFACE.md) at the private URL printed in your
terminal. You can preview drafts, test known answers, review changes, and roll back
published versions.

**Choose what your client can call.** The directory server loads every valid
workflow from its folder at startup. Keep drafts elsewhere. For tools that require
independent tests and approval before use, run the
[versioned library server](docs/TOOL_LIBRARY.md). Restart the server after changes.

## Scope and safety

- Use public, non-sensitive pages you have permission to automate. Review the
  actions and domains, including subdomains. Even a click on a link can change site state.
- Workflows can return text, typed fields, or [lists of records](docs/RECORD_OUTPUTS.md).
  [Pagination](docs/PAGING.md) follows supported Next links within a page limit.
  Check `complete` before treating a list as exhaustive.
- Login, persistent sessions, form submission, payments, uploads, messaging,
  challenge bypass, and hosted browser execution are outside the current scope.
- Keep recordings, traces, failure screenshots, and private dashboard URLs out
  of public issues. See the [browser policy](docs/BROWSER_POLICY.md) and
  [security reporting guide](SECURITY.md).

## Get involved

Try the [local walkthrough](docs/ONBOARDING_CHECK.md) and tell us where you got
stuck. A small example of a page that returns the wrong field is especially useful.
[Open an issue](https://github.com/browser-to-mcp/browser-to-mcp/issues/new/choose)
or read the [contribution guide](CONTRIBUTING.md) to send a fix.

[Documentation](docs/README.md) · [Roadmap](docs/BUILD_PLAN.md) · [Changelog](CHANGELOG.md) · [Apache 2.0 license](LICENSE)
