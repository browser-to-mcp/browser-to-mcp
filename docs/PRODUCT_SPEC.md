# Product Specification

## Status

This document describes the current V0 implementation and the boundaries for
the next milestones. Research notes and source comparisons live in the
[research repository](https://github.com/browser-to-mcp/research).

## Product

`browser-to-mcp` turns a reviewed browser workflow into a typed, permissioned,
replayable MCP tool.

```text
workflow YAML -> validate -> replay -> structured result + trace
```

The workflow is the source of truth. The runtime executes declared actions; it
does not ask an agent to rediscover the page on every run.

## V0 User

The first user is a developer who needs a reliable tool for a repeated,
read-only website task that has no suitable API.

The reference workflow searches Hacker News and returns visible page text:

```bash
uv run browser-to-mcp validate workflows/hn_search.yaml
uv run browser-to-mcp dry-run workflows/hn_search.yaml
uv run browser-to-mcp replay workflows/hn_search.yaml --input query=mcp
```

## Product Boundary

V0 does:

- load human-reviewable YAML workflow contracts;
- validate schema, permissions, step safety, domains, and assertions;
- replay declared read-only actions through Playwright;
- enforce a fresh browser context, request allowlist, action timeouts, and an
  overall run timeout;
- return structured outputs and action results;
- write redacted JSON traces and failure screenshots.
- inspect native WebMCP tool metadata without invoking native tools.

V0 does not:

- automatically repair published workflows;
- execute writes, payments, uploads, messages, or destructive actions;
- handle authentication-sensitive workflows;
- execute native WebMCP tools;
- provide hosted browsers, persistent profiles, or a public workflow registry.

## Workflow Contract

Each workflow declares its identity, permissions, typed inputs and outputs,
ordered steps, and success assertions.

Every step must explicitly declare:

```yaml
timeout_seconds: 30
risk: read_only
idempotency: safe
retry: none
confirmation: never
```

V0 attempts each declared step at most once and stops on action failure or
timeout. Every step must use `retry: none`; policy rejects `one` and `bounded`
before browser startup or MCP tool registration. Retry vocabulary retained in
the model does not imply execution support. Idempotency records safety intent
and does not enable retries. See [WORKFLOWS.md](WORKFLOWS.md) for the error
messages and contradiction-check precedence.

Every output is required and must map by step ID to an `extract_text`,
`extract_records`, or string-producing `download` step. Missing or unsupported producers are
rejected before browser startup. The engine parses integer, finite number,
and boolean outputs using explicit JSON rules while preserving string text.
It validates the complete result before declaring success, so CLI, MCP, and
traces agree on output types. Conversion failures use `assertion` errors at
`outputs.<name>`; `0` and `false` pass presence assertions. See
[OUTPUTS.md](OUTPUTS.md) for primitive conversion and redaction, and
[RECORD_OUTPUTS.md](RECORD_OUTPUTS.md) for bounded objects, lists, nulls, and empty results.

A [paging record step](PAGING.md) also produces its declared `status_output`
object. This summary contains `pages_read`, `complete`, and `stop_reason`; it
does not need a separate extraction step. Each summary has one paging owner.

V0 supports `goto`, `fill`, `press`, `click`, `wait_for_text`,
`extract_text`, `extract_records`, and permission-gated `download` actions. The workflow must be
`read_only`. Domains are explicit, and every navigation and page request is
checked against the allowlist.

Navigation placeholders support query values and individual whole path segments.
Inputs are encoded once as URL data; ordinary text substitution is unchanged.
See [WORKFLOWS.md](WORKFLOWS.md) for syntax, examples, restrictions, and compatibility.

## Runtime Flow

```text
YAML
  -> Pydantic model and policy validation
  -> typed input validation
  -> isolated PlaywrightReplayEngine
  -> declared actions and output extraction
  -> shared output conversion and validation
  -> success assertions
  -> structured result or stable failure
  -> redacted trace
```

The replay engine is shared by the CLI and local MCP server. The task builder
can prepare declarative drafts through a connected assistant or configured
provider; independent evaluation and explicit review precede publication.

## Safety Rules

The loader and replay boundary fail closed when:

- workflow or step risk is not `read_only`;
- a side-effect capability is enabled;
- authentication is required;
- a step omits a required safety declaration;
- retry and idempotency declarations conflict;
- a step requests unsupported retries (`one` or `bounded`);
- confirmation is requested, because V0 has no approval UI;
- a download is undeclared or lacks download permission;
- navigation or a page request leaves the domain allowlist.

Failures use stable categories such as `schema`, `permission`, `policy`,
`input`, `assertion`, and `runtime`.

## Interfaces

| Command | Purpose |
| --- | --- |
| [`record`](RECORDING.md) and [`author`](AUTHORING.md) | Capture a demonstration and review inputs and outputs before saving YAML. |
| [`jobs`](BUILD_JOBS.md) | Manage draft creation through a local worker. |
| [`validate` and `dry-run`](DEMO.md#validate-and-inspect-the-reference-workflow) | Check a workflow and inspect the plan without opening a browser. |
| [`replay`](DEMO.md#run-the-workflow-and-inspect-a-successful-trace) | Run a workflow and return JSON with trace information. |
| [`evaluate` and `check-evaluation`](DRAFT_CHECKS.md) | Compare a draft to expected results and verify the evidence. |
| [`server`](DEMO.md#connect-an-mcp-client) | Expose validated workflows from a directory over local STDIO MCP. |
| [`library`](TOOL_LIBRARY.md) | Manage tool versions and serve approved publications. |
| [`ui`](LOCAL_INTERFACE.md) | Open the local dashboard for creation, testing, publication, and run history. |
| [`discover`](README.md#inspect-native-webmcp-tools) | Inspect native WebMCP metadata and Permissions Policy state. |

Workflow-backed MCP tools and native WebMCP tools are separate interfaces. The
workflow server compiles reviewed YAML contracts and replays them through the
project's policy-bound engine. Native discovery only observes page-provided
metadata; it does not invoke, import, or convert those tools.

Historical implementation milestones:

- local STDIO MCP server and generated tool schemas ([issue #11](https://github.com/browser-to-mcp/browser-to-mcp/issues/11),
  [issue #13](https://github.com/browser-to-mcp/browser-to-mcp/issues/13));
- protocol-level MCP invocation tests ([issue #12](https://github.com/browser-to-mcp/browser-to-mcp/issues/12));
- native WebMCP discovery snapshots ([issue #14](https://github.com/browser-to-mcp/browser-to-mcp/issues/14)).

## Technical Choices

- Python 3.11+ and `uv`;
- Pydantic v2 for contracts and structured results;
- YAML for reviewed workflow files;
- Playwright Python for deterministic browser execution;
- Apache-2.0 license;
- official MCP Python SDK for the local workflow-backed server.

## V0 Completion Criteria

V0 is complete when a developer can validate a reviewed workflow, replay it
with typed input, expose it through a local MCP server, receive structured
output and provenance, and diagnose a deliberate failure from its trace.

The practical success metric is that a developer can turn a repeated,
read-only browser task into a reviewed tool in under ten minutes.

## Reviewed recording authoring

The `author` command reads a complete local recording, asks the developer to
review each action, binds inputs to specific fields, and lets them click visible
text to choose named outputs. It can also select a results area, repeated rows,
and relative fields for bounded records. It previews typed values and shows the full plan
before an explicit save. Export uses the normal loader, policy checks, and MCP
schema compiler. Files are published atomically without overwriting existing
workflows. Server restart is required; no hot reload or hosted editor is added.
See [AUTHORING.md](AUTHORING.md) for supported types and selection limits.

The controlled recording-to-MCP tests use real Chromium and a separate STDIO
server. They do not demonstrate general website reliability. Independent
new-contributor timing is still pending; see [ONBOARDING_CHECK.md](ONBOARDING_CHECK.md).

The verification path now includes thirty actual MCP calls against the controlled
catalog, exact trace identity and output types, deliberate failures, retry
refusals, and server cleanup. CI preserves measured JSON and test reports; see
[JOURNEY_CHECKS.md](JOURNEY_CHECKS.md). Automated first-result timing is reported
separately from the still-unmeasured newcomer completion target.
