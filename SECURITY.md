# Security policy

## Report a vulnerability privately

Use [GitHub's private vulnerability reporting form](https://github.com/browser-to-mcp/browser-to-mcp/security/advisories/new)
if available. If the form is unavailable, open a public issue titled
**Request for a private security contact** with no technical details. Wait for
a private channel before sharing a reproduction.

In your private report, include the affected commit or version, operating
system, what you expected, what happened, and a minimal example with invented
data. Please leave out real credentials, personal data, browser profiles,
dashboard URLs, and unedited traces. Avoid testing against someone else's service.

## Current scope

The project is in alpha. Include reports about the local CLI, Chromium runner,
recorder, task builder, dashboard, version library, or MCP servers. Examples
include a request reaching an unapproved domain, a secret appearing in a trace,
or an unreviewed draft becoming callable through the published library.

## Global npm upgrades

The global install hook checks the active Codex profile for Browser to MCP.
It can download the locked runtime dependencies and invoke the Codex CLI to
migrate existing, recognized server launchers. It checks saved settings before
each change and verifies the result. Custom or disabled entries stop migration.
The hook does not launch a browser, publish tools or approve workflows.
Use `npm install -g --ignore-scripts browser-to-mcp@latest` to skip the hook
and [review the migration manually](docs/README.md#upgrading-the-cli).

## Browser access

Use only public, non-sensitive pages you have permission to automate. Review
the YAML and each action first. Even a GET request can change server state.

- An optional [HTTP lookup](docs/WORKFLOWS.md#try-http-first) sends one GET
  to a reviewed public endpoint. It checks all resolved addresses, connects
  to a checked IP and retains the original hostname for HTTPS verification.
  It uses no cookies, credentials, environment proxies or redirects. Only
  enable it where direct access is permitted. The runner stops on recognized
  login, challenge and rate-limit responses. Detection can miss unfamiliar
  responses. Review the API and its access rules before use.
- Browser steps use fresh, sandboxed Chromium sessions.
  They allow HTTP(S) GET, HEAD and OPTIONS on declared hosts, including
  subdomains and **all ports**. Allow loopback only for trusted local demos.
- On single-page lists, each optional `permissions.resource_hosts` entry
  allows GET requests of one type to one exact HTTPS host on port 443.
  Local demos can use HTTP between loopback hosts. Scripts also require the
  SHA-256 of the exact observed URL. These grants never permit navigation,
  additional subdomains or writes.
- A single-page listing can keep validated rows after blocking an unknown
  external script, a worker constructor or an unapproved background GET,
  POST or preflight to another public host. Workers stay disabled. No such
  request is sent. Verification reports `blocked` and an unknown end of list.
  An empty result cannot pass. Recognized analytics scripts and font
  definitions can be skipped without changing the result. Same-host
  writes, form submissions and reviewed search mismatches still stop the run.
- A [reviewed public search](docs/WORKFLOWS.md#reviewed-public-searches)
  pins a versioned rule to one listing page. Only its exact scripts and data
  requests can load. The engine verifies script contents and sends fixed GET
  or JSON POST searches in fresh Playwright request contexts without page
  cookies, credentials, redirects or retries. Named GraphQL queries require
  the reviewed document and exact variables. No general POST grant exists.
  Bundled rules ship with the package. Local overrides require an exact
  review key and interactive terminal confirmation. Treat anyone with write
  access to your runtime home as trusted. Neither MCP proposals nor observed
  traffic grant permission. Blocked resource diagnostics omit paths,
  parameters, bodies and headers.
- Redirects, credential-bearing URLs, extra tabs, frames, workers, sockets,
  dialogs and uploads can fail a run. Review the final URL yourself if a page
  redirects. Login, writes and challenge bypass are unsupported.
- Downloads require a replay `download` step and `permissions.downloads: true`.
  The runner cancels the transfer and returns only the filename.
- Experimental `discover` inspects native WebMCP tool metadata without calling
  those tools. It shares the local browser lifecycle but uses a separate
  context outside the workflow policy.

Access diagnostics use up to 16 recent events per navigation and a few
summary signals. Only the explanation, stage, hostname, status and policy
codes can appear in the error message. The diagnostic never includes page
text, request bodies, cookies or URL parameters. Verification detection
requires multiple signals and can miss unfamiliar pages.

## Protect local data

Keep the [dashboard](docs/AUTHORING.md#describe-a-task) on loopback. Its
private URL grants access. Keep recordings, traces and library data private.
HTTP traces retain declared inputs and mapped outputs with workflow redaction,
timings and outcomes. Raw HTTP responses and headers are omitted.
Redaction can miss secrets, particularly in screenshots.

[Optional providers](docs/AUTHORING.md#optional-model-providers) can receive
task and page content. Keep credentials in the worker environment. Review
your assistant's data settings before connecting it to local tools.
