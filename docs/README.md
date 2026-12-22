# Browser to MCP guides

Start with the [local demo](../README.md#quickstart) to call a real MCP tool
against an included practice site. The guides below follow the path from a
first lookup to a reusable, reviewed tool.

## Try it

| I want to… | Start here |
| --- | --- |
| Run a tool from the terminal and inspect a trace | [Setup and demo](DEMO.md) |
| Connect an MCP client | [Local server configuration](DEMO.md#connect-an-mcp-client) |
| Use a browser dashboard | [Local interface](LOCAL_INTERFACE.md) |
| See pagination, duplicate rows, and errors | [Two-page practice catalog](PAGING.md#try-it-locally) |
| Record a lookup and call it with a different input | [Local book walkthrough](ONBOARDING_CHECK.md#a-walkthrough-without-an-external-website) |

## Build and review a tool

- **Record a demonstration.** [Capture a task](RECORDING.md), then
  [choose inputs and outputs](AUTHORING.md) and export a YAML workflow.
- **Describe a task.** [Prepare a draft with an assistant](TASK_BUILDER.md),
  [configure an optional model provider](MODEL_PROVIDERS.md), or
  [follow and cancel jobs](BUILD_JOBS.md).
- **Write YAML.** Review the [workflow contract](WORKFLOWS.md) and
  [browser restrictions](BROWSER_POLICY.md). Choose [individual fields](OUTPUTS.md)
  or [structured records](RECORD_OUTPUTS.md) with optional [pagination](PAGING.md).
- **Check and publish.** [Test against independent answers](DRAFT_CHECKS.md)
  before [publishing a local version](TOOL_LIBRARY.md). You can also expose
  selected published tools through [one catalog interface](CATALOG.md).

## Inspect native WebMCP tools

The experimental `discover` command lists tools a page already exposes.
It saves a snapshot without invoking the tools or turning them into workflows.
Use it only on trusted public pages. This separate inspection path does not
apply the workflow runner's [browser policy](BROWSER_POLICY.md#local-use-and-future-hosting).

```bash
uv run browser-to-mcp discover https://webmcp.sh/ \
  --browser-arg=--enable-features=WebMCPTesting
```

## Understand the project

| Topic | Guides |
| --- | --- |
| Design and scope | [Product specification](PRODUCT_SPEC.md) · [Build plan](BUILD_PLAN.md) |
| Example selection | [Book lookup](PILOT.md) · [Three-site pilot](THREE_SITE_PILOT.md) |
| Test evidence | [Recording through MCP](JOURNEY_CHECKS.md) · [Release checks](RELEASE_CHECKS.md) · [Readiness](READINESS.md) |
| Maintenance | [Contributing](../CONTRIBUTING.md) · [Security reports](../SECURITY.md) · [Release checklist](RELEASE.md) |

[Back to Browser to MCP](../README.md)
