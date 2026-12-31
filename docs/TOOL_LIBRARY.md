# Test and publish a local tool

The library keeps drafts private until you test and approve a specific version.
Publication makes a tool available to your local library server. Keep its
database and traces private.

In the [dashboard](AUTHORING.md#describe-a-task), keep the draft, supply an
independent evaluation plan and review the results before approving it.
The commands below walk through the same process for a YAML file.

## Choose who can use a workflow

Use the local library for personal workflows and the reviewed npm starters
for public examples. Keep hosted versions in their own accounts. We propose
keeping this distribution model for now. A public registry would need a
separate decision about ownership, moderation and revocation.

| Action | Who can see it | Where it runs and what it costs |
| --- | --- | --- |
| **Save a draft** | People with access to that private workspace | Saving does not schedule a run. Creating and testing it can involve permitted website visits and any chosen provider. |
| **Publish locally** | Clients connected to this library and people with access to its files | A fresh local read uses the reviewed HTTP or browser route. No model or hosted browser is required for replay. Local compute and any client charges still apply. |
| **Submit a public starter** | Anyone can read a public PR, including its history. An accepted starter can ship to npm users. | Submitting does not run it for anyone else. Each recipient reviews and enables a local copy. Live tests and calls contact the permitted site. |
| **Save to a Cloud account** | The account's operator and authorized clients, according to account access | An operator selects an approved hosted version. Setup and each hosted browser read can incur separate charges. A local approval never transfers. |

The dashboard's **Publish reviewed version** action publishes locally.
Submitting a starter is a separate contribution. Cloud selection is an
operator action. Neither is an upload button in the local dashboard.

### Choose a tool before building

1. For a local request, [look up the task](#find-a-saved-listing-by-task)
   with `lookup_only=true`. Compare the URL, fields, inputs, duplicate rules,
   page and detail limits, and permissions. For multiple matches, ask which
   version to use. Return the complete selection with the original task.
2. For no match, offer to [preview a starter](README.md#try-a-starter) or
   prepare a local draft. A preview grants no permission. Check any changed
   version or permission again. After retirement, stop old servers and look
   up the task again. If the page changed, [review a repair](#repair-a-saved-listing).
   A refusal stops the read. Never switch providers to get around it.
3. Choose Cloud only when the user requests it. Even a lookup sends the task
   to the account service. For `run_cloud_task`, look up the match first.
   Explain the destination, inputs, data leaving the machine, per-read charge
   and spending limit. If the cost is unknown, settle a limit before running.
   Only then send the full selection with `allow_paid_run: true`. Calling a
   named hosted tool directly requests execution. Hosted browsers can receive
   the task inputs and page data. A failed local lookup never triggers Cloud.

### Contribute or withdraw a starter

Prepare a clean example from the reviewed steps. Use public destinations
and invented test data. Replace personal defaults, account details, local
paths and private inputs. Exclude credentials, cookies, traces, recordings,
library files and approval receipts. Check the diff and branch history
**before** opening a public PR. Exposure begins at submission.

Reviewers should verify site permission, exact hosts, allowed operations,
limits, returned fields, duplicate handling and independent checks for
changed data, broken markup and refusals. Include the explicit
[starter list](../packages/cli/src/commands/templates.ts) and packaging
tests in the change. Follow the [npm release checks](../CONTRIBUTING.md#npm-cli).
A PR or staged version alone does not make a starter available on npm.

Review updates as new contributions. Recipients inspect the changed source,
permissions and plan, rerun independent checks and approve the new version.
To withdraw a starter, remove it from distribution in a subsequent release
and identify affected versions in the release notes. Earlier downloads and
activated local copies persist. Their owners must retire the affected tools
and stop old library servers. Revoke hosted access separately with the
account operator.

### Two people using the same catalog

Mira saves a practice clothing search, checks its answers and publishes v1
on her laptop. After a restart, her assistant can call it. Ravi's separate
library still has no match. He cannot see Mira's history or use her approval.

Mira decides to contribute a clean starter. She checks the public files
before submission. Once reviewers accept it and a verified release ships,
Ravi can inspect the packaged example in his own workspace. For the existing
clothing starter he can use `browser-to-mcp templates enable clothing --dry-run`.
He checks the destination, ten-page limit and expected answers. With permission
he runs the interactive command without `--dry-run`, reviews the tests and
approves the tested version locally. After restarting his library server,
he can request a fresh read with `max_pages=1`. He gets one page of current
results. His version, inputs and traces are independent of Mira's.

If the starter later changes, Ravi's saved tool stays on its approved version.
If the site revokes access, both users should stop reads and retire their
local copies. Neither should send a failed request to Cloud as a substitute.

Follow the implementation discussions for [sharing](https://github.com/browser-to-mcp/browser-to-mcp/issues/187),
[matching](https://github.com/browser-to-mcp/browser-to-mcp/issues/146),
[local activation](https://github.com/browser-to-mcp/browser-to-mcp/issues/66)
and [repairs](https://github.com/browser-to-mcp/browser-to-mcp/issues/69).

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
| `no_match` | Read `reasons` and the corresponding explanations in `details`. An empty library means no approved tools were loaded at startup. Check your local dashboard and restart your MCP client after approval. |
| `invalid_task` | Check the task and selection. Use `lookup_only` to test the corrected request offline. |
| `unavailable` | Review the current approval. A previous selection may have changed or no longer match your request. |
| `executed` | Check `outputs`, `partial` and `verification`. The reply also includes the version, fetch time in UTC and elapsed seconds. |
| `failed` | Keep the original error and follow `next_step`. Stop on refusal. Confirm a layout change before considering a repair. |

The four unsuccessful replies include `next_step` in both MCP text and structured
content. For example, a `detail_count` mismatch means the workflow could open
more pages than you requested. Keep your visit limit and look for a compatible
tool. A suggested `review_commands` entry only previews a starter when you run
it. The lookup itself never enables a starter or creates a new draft.

Only approved, read-only browser listings qualify. The page and fixed URL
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
  `static_only`. Use a named tool for separate feed permissions, frame reads,
  resource hosts, cursor continuation or saved filters.
- Without `details` and `max_pages`, lookup only considers a single page
  without detail visits. A `count` alone never authorizes extra pages.
  The trace keeps the full checked page. A short read is flagged as partial.

`reused` means the approved workflow ran again. Each execution reads the
current page. A failure never returns an earlier result or switches to Cloud.
For an explicit one-off read or new draft, use the separate jobs server.

### Find a tool that opens detail pages

Ask for the description and give the same [detail rule](WORKFLOWS.md#read-details-from-listing-links)
you reviewed. In this example the listing supplies two fields and each
linked page supplies the third.

```json
{
  "lookup_only": true,
  "task": {
    "start_url": "https://jobs.example.org/openings",
    "fields": {
      "title": {},
      "job_url": {"link_path_prefix": "/jobs/"},
      "description": {}
    },
    "unique_by": "job_url",
    "static_only": true,
    "details": {
      "link": "job_url",
      "path": "/jobs/*",
      "max_visits": 20,
      "fields": ["description"]
    }
  }
}
```

The link, path, visit limit and set of detail fields must match exactly.
Keep the listing's HTML-only setting even though detail pages always run
with scripts off. A smaller `count` requires a tool that can stop before
opening extra detail pages. Otherwise lookup reports `detail_count` and
opens no pages.

### Find a tool that follows more pages

This example looks up a [reviewed clothing catalog](../examples/catalog/clothing.yaml)
for up to ten linked pages.

```json
{
  "lookup_only": true,
  "task": {
    "start_url": "https://test.listly.io/en/pagination/basic",
    "fields": {
      "title": {},
      "price_text": {},
      "product_url": {"link_path_prefix": "/goods/"}
    },
    "unique_by": "product_url",
    "max_pages": 10
  }
}
```

- Put `max_pages` in `task`. Reserve `inputs` for URL values. A fixed page
  limit must match exactly. A tool with a page limit input also accepts
  smaller limits. The match shows the reviewed ceiling and status output name.
- For scroll or Load more, also set `paging_mode` to `scroll` or `load_more`.
  Here `max_pages` limits the batches. Supply `count` to request more than
  one batch. Omitting it reads only the first batch.
- Linked pagination can read up to `max_pages` even with a smaller `count`.
  The status output describes the actual pages read. Check `verification`
  for the returned rows and whether the request was satisfied. Reaching
  a limit alone never proves that the catalog ended.
- If the reviewed tool also visits details, supply both rules.

## Repair a saved listing

A page may move its price from one element to another. Keep the failed
call's trace. Use the same library directory you used when publishing.
If you set a custom directory, put `--directory PATH` after `library` in
each command below.

### Understand the failure

```bash
uv run browser-to-mcp library repair inspect TRACE.json
```

This reads the trace offline. A failed saved MCP call also includes guidance
in `_meta.diagnosis`. If the call failed before recording a trace, you can
inspect its structured error JSON instead.

- A verified empty list is a valid result. An unreadable list is a failure.
- Correct invalid inputs. Check availability after an outage. Stop on
  refusal, sign-in or a withdrawn approval.
- A missing required field can indicate a layout change. Confirm what changed
  independently. A timeout alone cannot establish that the layout changed.
  If you confirmed the results area moved after navigation succeeded, use
  `inspect TRACE.json --confirm-layout` to check that specific failure.

Repairs support fixed, public, single-page record lists with no input fields.
They can change selectors for the results area, rows or fields. Destinations,
permissions, field meanings, deduplication, assertions and other behavior must
stay the same. A new paging mechanism needs separate review.

### Prepare a change offline

```bash
uv run browser-to-mcp library repair inspect TRACE.json --export fix
```

Choose a new private folder. For a confirmed results-area timeout, also pass
`--confirm-layout` here. Edit only the affected selector in `fix/candidate.json`.
For example, if the price moved from `.price` to `.cost`, the selector
`.price, .cost` can support both layouts when exactly one matches.

In `fix/case.json`, fill in `fixture_html` with a small public or invented
example of the changed markup. It must reproduce the same failure on the
original tool. Keep the independently checked answer from the original
demonstration. Never paste a logged-in page, cookies or private data.

```bash
uv run browser-to-mcp library repair propose TRACE.json fix/candidate.json fix/case.json \
  --revision REVISION --confirm-layout --attempt-limit 2 --max-seconds 90
```

Use the revision from inspection. This saves a separate draft without making
a website request. Each accepted draft uses one attempt, including a draft
you cancel. Choose one to three attempts per original version and one to 300
seconds per attempt. You may lower those limits. The draft uses no hosted
browser or model.

### Test, review and switch

```bash
uv run browser-to-mcp library repair review TOOL_ID NEW_VERSION
uv run browser-to-mcp library repair test TOOL_ID NEW_VERSION \
  --revision DRAFT_REVISION --plan-sha256 PLAN_SHA --approve-plan
uv run browser-to-mcp library repair review TOOL_ID NEW_VERSION
```

Check the failure, selector differences, permissions, cases and budget first.
Use `tool.id`, `version.version`, `tool.revision` and `plan_sha256` from the
draft. Use the full hashes including their `sha256:` prefix.

Testing first checks the original and proposed versions on the changed HTML
with scripts and network access disabled. The remaining checks use the
original plan and may visit the approved website. The failed call is never
automatically retried. A failed, skipped or blocked check stops the repair.
The time limit includes verification of the saved evidence. If time runs out
or you cancel, the attempt stays spent and the draft cannot be published.
The original version stays active.

To stop a draft or a running check, use its current revision in another terminal.

```bash
uv run browser-to-mcp library repair cancel TOOL_ID NEW_VERSION --revision CURRENT_REVISION
```

If the status is `tested`, review every result. To switch, use the **new**
`tool.revision` and `version.sha` from the tested repair.

```bash
uv run browser-to-mcp library publish TOOL_ID NEW_VERSION \
  --revision TESTED_REVISION --candidate-sha256 NEW_SHA --approve
```

Restart the MCP client and make a fresh call. To restore an earlier approval,
review that version to get its hash and the current tool revision.

```bash
uv run browser-to-mcp library review TOOL_ID OLD_VERSION
uv run browser-to-mcp library rollback TOOL_ID OLD_VERSION \
  --revision CURRENT_REVISION --candidate-sha256 OLD_SHA
```

Restart again after rollback. These are manual checks. No scheduler or
notifications are enabled.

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
