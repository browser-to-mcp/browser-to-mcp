# Changelog

## Unreleased

- Find approved workflows that read detail pages or follow more pages.
  Requests must specify the approved scope. Lookup stays offline.
- [Review a local draft](docs/AUTHORING.md#approve-a-tool-on-this-computer)
  with guided test cases, a permissions summary and separate approval.
- Explain missing, incompatible, retired and failed searches with a next
  step in both structured and plain text MCP responses.

## npm 0.0.1-alpha.34 - 2026-12-31

- [Repair a saved listing](docs/TOOL_LIBRARY.md#repair-a-saved-listing)
  when a website changes. Check the proposed selectors against the original
  answers and a new example before choosing whether to switch versions.

- [Find an approved local listing by task](docs/TOOL_LIBRARY.md#find-a-saved-listing-by-task)
  and get fresh results without a new build. Check for matches offline and
  choose between multiple approved searches before opening a page.

## npm 0.0.1-alpha.3 - 2026-12-23

- Stage the npm CLI with GitHub Actions provenance after the checks on
  `main` pass. Public release requires maintainer approval on npm.

## npm 0.0.1-alpha.2 - 2026-12-23

- Add the `browser-to-mcp` npm CLI with automatic runtime setup, five read-only
  starters and `browser-to-mcp connect codex` for build jobs and approved tools.
- Add `templates enable` for reviewed catalogs and `doctor` to diagnose
  sandboxed browser startup. Verify an MCP tool call from the packed CLI.

## Other changes since the Python preview

- Keep scripts off when a saved HTML-only search runs again. Older drafts
  that lost this restriction must be rebuilt.
- Use Chromium for eligible [public feeds](docs/WORKFLOWS.md#read-titles-in-feed-order)
  and temporary HTML reads. Show the feed transport and explain whether the
  page or the feed refused access. Stop on a 403 during a feed-only read.
- Support a [separately approved HTTPS listing](docs/WORKFLOWS.md#read-a-public-json-listing)
  that reads one JSON response without launching a browser.
- Start submitted Codex jobs automatically and support temporary single-page
  previews without retaining a workflow. Identify Chromium launch crashes and
  refresh matching MCP registrations when reconnecting after an npm upgrade.
- Add optional public JSON lookups for single items with one browser
  fallback for invalid results or an HTTP timeout. Show the method and
  timing in run history and traces. Defer npm browser setup until needed.
- Add a [local MCP demo](examples/local_demo.py), four [guides](docs/),
  contribution templates and the full Apache 2.0 license. Support custom
  Chromium installations via `PLAYWRIGHT_BROWSERS_PATH` in the demo client.
- Require Chromium's sandbox, report startup and trace storage errors,
  and reject non-finite inputs and unsupported retry settings.
- Encode URL inputs once, restrict placeholder positions and validate
  typed outputs before reporting success. Improve trace redaction.
- Add a one-tab recorder, guided authoring and a local dashboard for
  building, previewing and testing tools. Preserve browser policy and
  timeout details when a build fails.
- Add independent draft evaluation, isolated failure fixtures and a local
  version library with approval, rollback, retirement and audit history.
- Support bounded pagination, single-page catalogs and a shared
  `collect_catalog` tool. Include [book, laptop and clothing examples](examples/catalog/).
- Run Python tests in eight parallel groups. Split long builder and paging
  checks while keeping each measured journey on one runner. Check documented
  examples separately on pull requests limited to approved documentation files.

## 0.0.1a1 - 2026-07-27

- Published the first private V0 pre-release for repository collaborators.
- Included the reproducible Hacker News workflow, local MCP demonstration,
  redacted trace format, and read-only policy boundary.
- Added the clean-checkout demo, contribution guide, security policy, and
  release checklist.
- Added explicit waiting for asynchronously rendered Hacker News results and
  tag-driven distribution packaging.
