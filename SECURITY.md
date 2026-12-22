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

## Run workflows with care

- Review YAML and the domains it permits before running it. An allowed hostname
  includes subdomains. Use public, non-sensitive data that you have permission to access.
- A link can trigger a change even with a GET request. Only demonstrate
  actions you know are read-only. See [browser restrictions](docs/BROWSER_POLICY.md).
- Keep the [local dashboard](docs/LOCAL_INTERFACE.md) on loopback. Its private
  URL grants access. Do not share it or expose the service through a public proxy.
- Inspect recordings, screenshots, and traces before sharing any excerpt.
  Redaction cannot remove private information from images.
- The [optional model provider](docs/MODEL_PROVIDERS.md) can receive task and
  page information. Keep provider credentials in the worker environment.

Reports are triaged before public discussion. A fix should include a focused
regression test where practical and document any change to the safety boundary.
