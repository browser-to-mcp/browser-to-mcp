# Test and publish a local tool

The library keeps drafts private until you test and approve a specific version.
Publication makes a tool available to your local library server. Keep its
database and traces private.

In the [dashboard](AUTHORING.md#describe-a-task), keep the draft, supply an
independent evaluation plan and review the results before approving it.
The commands below walk through the same process for a YAML file.

## Test a draft

For a new draft, choose **Suggest test cases** in the dashboard or run
`browser-to-mcp suggest-tests draft.yaml > proposed.json`. This reads the
workflow offline. It leaves the answers blank and keeps your existing plan separate.

1. Fill in `requirements_source` with the original request and `expectations_source`
   with the independent source you checked. Keep the `proposed_for` details intact.
2. Review the cases. Replace blank inputs or omit unused optional ones. Include
   a new search with a different answer, and use a separate example for broken pages.
   Supply exact `expected` outputs or refusals like those in the catalog plan below.
   Never copy a preview as proof.
3. Choose `controlled` for a test site, `live` for an approved website or `mixed`
   for live checks with inline HTML fixtures. Check the destinations, time limits
   and expected answers before approving. Only evaluation runs the workflow.

The report shows which checks used HTTP, Chromium (`playwright`) or both.
If the draft or answers change during testing, review the changes and run
again with a fresh plan hash. Inconclusive results cannot approve a draft.

### Check a title feed

For a [title feed draft](WORKFLOWS.md#read-titles-in-feed-order), write down
the expected titles in order using a separate source. Apply the draft's
duplicate rule. For example, the builder keeps the first occurrence of each
title. Two jobs can have the same title.

Use `controlled` if you run a test site that serves a different response for
each check. For an approved website, use `mixed`. Keep one demonstration on
the real page. Give each remaining example its own `fixture_html` page and
`fixture_feed` JSON object. These examples run offline with scripts disabled.
Use invented public data because the library keeps a copy of the plan.

Here is a changed list for a profile that reads `jobs[].role` into `result`.
Match your profile's field names and include a total if it requires one.

```json
{
  "id": "changed",
  "covers": ["changed_page"],
  "inputs": {},
  "fixture_html": "<main></main>",
  "fixture_feed": {"jobs": [{"role": "Writer"}, {"role": "Editor"}, {"role": "Writer"}]},
  "expected": {
    "outcome": "outputs",
    "outputs": {"result": [{"title": "Writer"}, {"title": "Editor"}]}
  }
}
```

Check a different successful list, duplicate titles, a row missing its
title, a valid empty list and a restricted page. For the empty check use
`"covers": ["zero_results"]` and `"fixture_feed": {"jobs": []}`. If your
extraction step is named `result`, the expected refusal is
`{"outcome":"error","category":"permission","path":"steps.result"}`.
A blocked request or broken response cannot prove an empty feed. If a live
page refuses access, stop and review the failure.

Review `report.md` and the saved traces before publishing. An offline trace
shows `feed_transport` as `fixture`. A passing `feed_order` check verifies the
returned titles and their positions. Coverage stays partial. It says nothing
about how many jobs exist or where they appear on screen. Changing the draft,
the reviewed profile or the answers requires a fresh check and approval.

### Local example

Start the [local catalog](WORKFLOWS.md#local-catalog) and leave it running.
Review the [plan](../examples/evaluation/catalog.json) against the expected
rows and errors. For your own tool, write expected answers independently of
the browser output. Cover changed inputs, empty results and broken pages.

```bash
uv run browser-to-mcp library import examples/paging/catalog.yaml --origin 'Local catalog'
shasum -a 256 examples/evaluation/catalog.json
```

Replace `TOOL_ID` with the returned `tool.id` and `PLAN_HASH` with the 64
hexadecimal digits from `shasum`. This example uses library version `1`.
Use a fresh evidence directory for each attempt.

```bash
mkdir -p reports
uv run browser-to-mcp evaluate examples/paging/catalog.yaml examples/evaluation/catalog.json \
  --suite-sha256 sha256:PLAN_HASH --evidence-dir reports/catalog-1
uv run browser-to-mcp library test TOOL_ID 1 \
  --evidence-dir reports/catalog-1 --suite-sha256 sha256:PLAN_HASH
uv run browser-to-mcp library review TOOL_ID 1
```

The library verifies the exact YAML, plan and traces. If the version is
`failed`, correct the problem and import a new version with `--tool-id TOOL_ID`.
Use the new `version.version` in subsequent commands.

## Approve and serve

Inspect the workflow, allowed domains, assertions and results. Only proceed
if you approve them. Replace `REVISION` with `tool.revision` and
`CANDIDATE_SHA` with the full `version.sha`, including `sha256:`.

```bash
uv run browser-to-mcp library publish TOOL_ID 1 \
  --revision REVISION --candidate-sha256 CANDIDATE_SHA --approve
```

In the [client configuration](README.md#client-configuration), replace
`args` with `["run", "browser-to-mcp", "library", "server"]`. Restart the
client after publishing, rolling back or retiring a version. Named tools
keep the versions loaded at startup. Task lookup also checks whether a
version is still approved before it runs.

Use `library history TOOL_ID` to inspect changes. See `library rollback --help`
to restore an approved version or `library retire --help` to withdraw a tool.

For [fixed catalogs](../examples/catalog/), a server can group compatible
published workflows under `collect_catalog`. For example, after separately
reviewing and publishing `travel_books`, add `--catalog books=travel_books`
to the library server and call it with `{"catalog":"books","max_pages":1}`.

## Find a saved listing by task

Ask your assistant to use a saved search for a specific page and say which
fields to return. You can leave out the tool name. The local library server
offers `run_saved_task` even when the library is empty. If an existing workflow
has that name, the server keeps it and calls the lookup tool `run-saved-task`.

For example, these arguments check for an approved HTML-only search on an
invented board. Lookup stays offline. It opens no browser and starts no build.

```json
{
  "lookup_only": true,
  "task": {
    "start_url": "https://jobs.example.org/openings",
    "fields": {
      "title": {},
      "job_url": {"link_path_prefix": "/jobs/"}
    },
    "unique_by": "job_url",
    "static_only": true,
    "count": 20
  }
}
```

Omit `lookup_only` to run a single match. To use a specific match from an
earlier lookup, copy its entire `selection` object alongside `task`. It pins
the tool ID, version and both digests. A changed or retired selection stops
the request. The server never silently chooses a replacement.

| Reply | What to do |
| --- | --- |
| `matched` | The offline check found one match. Run it when you want fresh data. |
| `choose` | Compare the descriptions and limits. Ask the user which selection to run. No page has been opened. |
| `no_match` | Read the reasons. Review a suggested bundled starter with `--dry-run` or explicitly request a new draft. |
| `executed` | Check `outputs`, `partial` and `verification`. The reply also includes the version, fetch time in UTC and elapsed seconds. |
| `invalid_task`, `unavailable` or `failed` | Check the request, approval or reported failure. A refusal ends the read. |

Only single-page, read-only browser listings qualify. The page and fixed URL
text must match exactly. For a parameterized URL, use the original template
such as `https://jobs.example.org/openings?q={{query}}` and supply
`"inputs": {"query": "designer"}` inside `task`. Use public values only.
The input types and constraints must still pass the saved tool's checks.

- Supply the exact field set. An empty field specification means a required
  string. Use `type`, `nullable` and `link_path_prefix` to match other fields.
- Rows stay in page order. With `unique_by`, repeated keys are deduplicated.
  Otherwise duplicates are rejected. Set `duplicates` explicitly to match
  another reviewed rule such as `keep`.
- By default the page host is the only allowed domain. Extra domains must
  match an explicit `allowed_domains` list. HTML-only access must match
  `static_only`. Separate feed permissions, frame reads, resource hosts,
  detail visits and pagination stay outside this first version.
- Omit `count` for the first page. A count may only lower the approved limit.
  The trace keeps the full checked page. The reply returns the requested
  prefix and flags a short or incomplete read as partial.

`reused` means the approved workflow ran again. Each execution reads the
current page. A failure never returns an earlier result or switches to Cloud.
For an explicit one-off read or new draft, use the separate jobs server.

## Check a saved job search after a restart

From the repository root, use Node.js 22 or later and uv. The package test
installs a private copy in a temporary folder. It uses a local job board and
the settings from `connect codex --dry-run`. Your Codex profile stays unchanged.

```bash
npm ci --ignore-scripts
npm test
npm run test:pack
```

The test builds one search. It checks two jobs with the same title and
different links, one repeated link, an empty board and a missing title.
After approval, the test changes a job's title and link before each of ten
runs. Each run starts a new MCP server and browser. It must return both
current jobs in order using the approved version and the original permissions.
A separate check finds the same workflow by task, changes a title without
changing the number of rows and verifies the new result. It also checks that
a later refusal returns no earlier rows.

Look for `test_installed_saved_search` in the npm test output. Each line shows
the elapsed time, version, outcome, job count and provider counts. A missing
title, HTTP 403 or cancellation must give an error with no results. The job
count is `null` when the page could not be verified.

The local trace records `metadata.usage` for each measured replay. Expect
one local launch, zero requests for a hosted browser and zero model requests
in this test. The counts cover attempts through the browser manager and model
transport, including refused requests. An older trace without this field has
unknown usage. Fees and calls made separately by your assistant are outside
these counts.

For the three test sites, the search and catalog jobs each save a report
with 90 planned checks. See `replay_summary` in `release.json` and `catalog.json`
for passed, failed and missing calls and total replay time. The individual
results are in `runs`. Use the [pilot worksheet](PILOT.md) to record live
website attempts and work with volunteers separately.
