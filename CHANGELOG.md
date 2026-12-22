# Changelog

## Unreleased

### Getting started

- Add a [local catalog demo](examples/local_demo.py) with a complete MCP call,
  three sample products, and a saved trace. The demo client now respects
  `PLAYWRIGHT_BROWSERS_PATH` for custom Chromium installations.
- Add a [guide index](docs/README.md), setup troubleshooting, contribution
  templates, and the full Apache 2.0 license.

### Runtime

- Require Chromium's sandbox and report browser startup errors.
- Reject non-finite numeric inputs in the CLI and MCP server.
- Report trace storage problems separately from workflow results.

### Catalogs, authoring, and review

- Add the reviewed Listly clothing catalog with exact ten-page live/MCP evidence,
  current sale prices, and retained blocked/expired attempts. Pace sequential
  pages at least one second apart within the existing timeout. Allow paged drafts
  to use isolated first-page refusal fixtures without permitting fixture paging.
- Verify nine independently tested fixed-catalog builds and 90 shared
  `collect_catalog` calls, separately from the existing search-tool journey.

- Add the reviewed TestingURL laptop catalog and a literal text separator for
  prices beside ratings. Retain original-site refusals and replacement live checks.

- Support reviewed single-page catalogs and include the fixed travel-book example,
  with live shared-tool checks and a refusal if a Next link appears.

- Add one `collect_catalog` interface for selected published catalogs, with strict
  page limits, consistent results and the original workflow trace and approval.

- Add explicitly labelled offline failure-page fixtures to independent live-draft
  evaluations (#66), with scripts disabled, network isolation and verified trace
  identity. Keep ordinary browser execution and publication requirements intact.

- Preserve safe browser-policy reasons, navigation timeouts and unsuccessful HTTP
  responses in task-build errors (#62/#66). Keep third-party requests blocked;
  record the laptop and clothing trials as unsupported under the current hosts.

- Check nine builds and 90 published MCP calls across three local layouts (#66).
  Let callers choose fewer pages within the reviewed limit. Keep live-site and
  real-user results separate; the release checks remain open.

- Add a loopback-only local interface for task creation, job questions, previews,
  independent evaluation, full review, explicit publication and run history (#65).
  Reuse the existing worker/evaluator/library/replay services, support client-led
  or worker-provider creation, and protect local controls with origin/host/token checks.

- Add a local version library with evidence-bound review, atomic publication,
  rollback, retirement, audit history and pinned MCP/trace identities (#64).

- Add a one-tab Chromium recorder for public read-only demonstrations (#46).
  Save versioned local drafts with executable targets, coalesced typing,
  ordered diagnostics, explicit partial saves, and exclusive private files.
  Keep browser event listeners in the recorder's bundled assets directory;
  honor saved selectors on replayed key presses.
- Validate named output producers before browser startup and share strict
  primitive parsing across CLI, MCP, and typed JSON traces (#45). Preserve
  valid zero/false values and redact nested sensitive text; omit failure
  screenshots for runs with provided sensitive inputs.
- Reject unsupported `retry: one` and `retry: bounded` settings consistently
  across validation, dry-run, replay, and MCP startup (#44). Preserve the
  existing non-retryable contradiction error and single-attempt execution.
- Encode navigation inputs once as URL data in query values and whole path
  segments, preserving fixed parameters and fragments (#43).
- Reject unsupported URL placeholder positions before browser startup; retain
  runtime domain checks and plain-text substitution for other action fields.
- Verify decoded inputs through CLI and MCP replay against a local HTTP server.

## 0.0.1a1 - 2026-07-27

- Published the first private V0 pre-release for repository collaborators.
- Included the reproducible Hacker News workflow, local MCP demonstration,
  redacted trace format, and read-only policy boundary.
- Added the clean-checkout demo, contribution guide, security policy, and
  release checklist.
- Added explicit waiting for asynchronously rendered Hacker News results and
  tag-driven distribution packaging.
