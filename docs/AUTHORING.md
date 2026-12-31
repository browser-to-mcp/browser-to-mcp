# Create a tool

After [setup](../README.md#quickstart), choose one of the paths below.
Use only [permitted, read-only actions](../SECURITY.md#browser-access).
Recording captures real clicks and typed text.

## Record a book lookup

Start the included practice site in one terminal. Leave it running until the
last lookup finishes.

```bash
uv run python tests/authoring/catalog.py --port 8765
```

In a second terminal, open the first book in a fresh browser.

```bash
mkdir -p recordings pilot-workflows
uv run browser-to-mcp record \
  http://127.0.0.1:8765/catalogue/a-light-in-the-attic_1000/index.html \
  --allow-domain 127.0.0.1 --workflow-dir pilot-workflows \
  --draft recordings/book.recording.json
```

When the book appears, type `stop` in the terminal. Use `cancel` to discard.
Only complete recordings can become tools. Keep drafts outside the server
directory and use new filenames for each attempt.

```bash
uv run browser-to-mcp author recordings/book.recording.json \
  --output pilot-workflows/book.yaml
```

1. Review the events and allowed hosts. Approve replay and name the tool
   `catalog_product_lookup`.
2. Add a required string input `product_slug` with minimum length 1. Bind it
   to `0/path:2`. Skip additional inputs and the readiness wait.
3. Click the heading in the **main product area**, then press Enter in the
   terminal. Expect **A Light in the Attic**. Repeat for the price **£51.77**.
   The sidebar shows the wrong book. Name the outputs `title` and `price`,
   both strings so the currency symbol survives.
4. Review the YAML, type `save`, then call the tool with a different book.

```bash
uv run python examples/mcp_demo.py --workflow-dir pilot-workflows \
  --tool-name catalog_product_lookup --input product_slug=shakespeares-sonnets_989
```

Expect **Shakespeare's Sonnets** and **£20.66**. An empty slug should fail
input validation. The `changed-layout` slug should fail at the missing title.
Stop the practice site with Ctrl+C.

## Describe a task

On macOS or Linux, run `uv run browser-to-mcp ui` and open the private URL
printed in your terminal. The dashboard starts its own worker.

1. In **MCP setup**, copy the build-jobs configuration into your assistant
   and reconnect. The assistant proposes the workflow using its existing model.
2. Under **New task**, enter a public URL, allowed hosts, a description,
   example inputs and the fields you want. Choose one record or a bounded list.
3. Start the build. Ask the connected assistant to read the waiting job and
   submit its proposal. Answer questions in **Build jobs** and preview the draft.
4. Keep the draft for [independent tests and review](TOOL_LIBRARY.md).
   Keeping it does not publish it.

For Codex, `browser-to-mcp connect codex` registers `jobs server --managed`.
Submit tasks directly over MCP. The server runs each submitted phase in an
isolated process, or shares the queue with the dashboard if it owns the lock.
Polling never starts a job. For an externally managed queue, pair
`uv run browser-to-mcp jobs server` with `uv run browser-to-mcp jobs worker`.
See `uv run browser-to-mcp jobs start-task --help` to queue a JSON task.
Use `jobs read JOB_ID` or `jobs cancel JOB_ID` to manage an attempt.

For either MCP start tool, generate a fresh lowercase, hyphenated UUIDv4
for `request_key`. Reuse it only for an identical request. After a successful
start, use the returned `id` as `job_id` to read the job or submit a proposal.

## Approve a tool on this computer

1. In **Build jobs**, choose **Keep in library for independent tests**.
   If your assistant gave you a build job ID, enter it in **Review & tests**
   and choose **Find this build**. An imported job opens its original version
   even after a newer draft was saved. A recent unsaved job opens in **Build
   jobs**. Check its status and keep it explicitly. The lookup never starts a
   read or saves a draft. For other drafts use **Tools → Review latest** or
   **Manage versions → Version history**. Check the version, websites, fields,
   limits and full contract.
2. Choose **Suggest test cases** to prepare checks offline. Supply the request,
   your separate answer source and the test environment. Enter the expected
   values or exact error for each case. For an invalid-input test, the
   intentionally invalid value is fixed. Fill in the other inputs normally.
   Leave optional limits blank to use the approved defaults. For a list,
   paste spreadsheet rows in the displayed column order without a header. Use the JSON editor for cells
   containing tabs or line breaks. You can also open an [independent test
   plan](TOOL_LIBRARY.md#test-a-draft) from a local JSON file. Detail and
   embedded pages require controlled or permitted live checks across all
   relevant documents. If the fixed URL has no inputs for a changed-page
   example, prepare a separate test plan before approval.
3. Review the answers and approve **Evaluate this exact version**. Checks can
   visit the permitted website. A preview cannot supply the answer key.
4. Open **Review tested version** in **Run history**. Check each outcome and
   any limitations. If the version failed, fix the issue and save a new draft.
   If it passed and you approve it, choose **Publish reviewed version**.
   Note the name and version on the confirmation card. Open **Connection
   instructions** if needed and restart the library server. Ask the assistant
   to find that tool by name and confirm its version before using it.
   Publishing here leaves Cloud and the public npm package unchanged.

## Browser sessions and access errors

Builds and replays use a fresh local, sandboxed Chromium session without a
window. Recording and interactive selection open a separate window and need
a desktop display. No personal browser profile, extension or cloud account
is needed. Each session closes its context and browser on exit, including
cancellation. A successful reviewed HTTP lookup skips the browser entirely.

If a read stops, check the error message in the CLI, MCP or dashboard.
It includes the stage, host and main HTTP status when known. For example,
a 403 on the main page means access was denied, even if an embedded frame
also failed. A 403 on an optional image alone says nothing about the listing.

| Reason | Next step |
| --- | --- |
| `access_denied`, `sign_in_required`, `verification_required` | Choose a permitted page available without sign-in or verification. |
| `rate_limited` | Wait before making another request. |
| `redirect` | Review the final public URL before using it. |
| `blocked_dependency` | Check whether a reviewed script or data response changed. |
| `insufficient_evidence` | Check the original error and blocked resources. The cause is uncertain. |

An access failure leaves results unverified. A preview can show only part
of the list. Never interpret a stopped run as proof that there are no rows.
The engine keeps the original policy error and does not switch browsers,
request extra access or try to complete a verification step.

## Large listings

New single-page list tasks default to 500 rows. Set `max_items` to lower
the limit. Numbered lists still default to 50 rows and allow up to 100.
Existing workflows keep their limits. If a single page exceeds its limit,
the preview stops with `listing_row_limit`. Narrow the listing or increase
the limit within the allowed range.

When the page exceeds 600 elements or 64 KiB of context, the builder looks
for repeated rows. In `read_task_context`, `sampled_groups` shows how many
siblings exist and how many examples are shown. A `focused` view also omits
surrounding content. Choose a selector for the whole list. Preview checks
the actual rows against the sampled group before accepting the draft.
If you see `listing_incomplete`, check the selector or inspect the page
again if the list changed. The preview checks the first page only.

For dynamic listings, allow four extra browser actions for one correction.
If the builder asks again, read the fresh context and revise the selectors.
The job keeps its deadline, permissions and original budgets, including a
512-request limit across browser sessions. Provider corrections need a
second model request within the original allowance.

## When a listing needs another host

Regular array tasks automatically use a [reviewed search](WORKFLOWS.md#reviewed-public-searches)
when the exact page matches. Leave `resource_hosts` and `read_profile` unset.
Check **Build jobs** or `read_build_job` for the rule, its requests and any
blocked resources. A missing stylesheet can be harmless. If the required data
never arrives, report the result as unverified.

For an unsupported single-page listing, the dashboard still offers a separate
manual GET retry. Review the observed resource first. An approved script is
limited to the observed URL by `script_url_sha256`. This grant applies to the
new build and its draft. Keep `allowed_domains` unchanged. Adding a host
cannot authorize a POST.

### Build a draft for distinct titles from a reviewed feed

Choose **Read distinct titles from a reviewed feed** under **New task**.
Enter the exact reviewed page and only its hostname. The builder gets the feed
address from the approved profile. It checks the page with site scripts off
and reads one batch, even if the page has no visible job cards.

For MCP, call `start_task_build_job` with a fresh `request_key`, a budget of
at least three browser actions and a task like this one. Replace the example
page and host with a [reviewed listing](WORKFLOWS.md#review-a-new-listing-locally).

```json
{
  "name": "list_titles",
  "description": "Read distinct job titles in feed order",
  "start_url": "https://jobs.example.test/board",
  "allowed_domains": ["jobs.example.test"],
  "feed_only": true,
  "shape": "array",
  "inputs": {},
  "fields": {"title": {"description": "Job title"}}
}
```

Leave `read_profile` unset. The builder saves its exact version in the draft.
The profile must allow one public GET with no scripts. Extra fields, other
requests, paging and HTML-only mode are incompatible with this choice.
If the page or feed refuses access, the job stops.

For a draft alone, omit `retrieve` and `temporary`. Check `read_build_job` for
the review question. This path needs no model proposal. Keeping the draft saves
it privately. Publication still requires independent evaluation and approval.
For results and a draft together, use `retrieve=true`, `temporary=false` and at
least four browser actions. Execution checks the same batch again without a
second feed request.

The builder normalizes spaces and keeps each title the first time it appears.
“Designer”, “Writer”, “Designer” becomes “Designer”, “Writer”. Different jobs
can share a title. The result is partial because screen order and full coverage
are unverified. [Check the saved draft against independent answers](TOOL_LIBRARY.md#check-a-title-feed)
before approving that version for reuse.

## Temporary reads

Ask for the results you need, for example “Find the first 20 distinct job
titles on this page in order. Save nothing.” Include a public URL. The
managed jobs server uses a fresh local browser session. With no number,
it reads the first batch.

For MCP clients, call `start_task_build_job` with `retrieve=true`,
`generation=client` and a concrete array task. Pass `count` at the top level
and set `task.unique_by` to the identity the user requested. Leave
`temporary` unset for a disposable read. Only set `temporary=false` when
the user also requested a local draft. Omit both flags for a draft alone.

- Grant seven browser actions for the first batch and one more per additional
  batch. A 50-batch run uses at most 56. Set `budgets.output_bytes` to
  524288 for larger listings. Keep `task.max_items` separate from `count`.
- Leave paging settings unset for automatic detection. An explicit count
  lets the planner use a reviewed feed, a clear Load more button or a
  scrollable list. Page height alone is insufficient. Explicit limits win.
- The engine can read simple title lists directly when public structured
  data matches every visible heading in order. It reads the visible rows.
  On other layouts, wait for a `draft_proposal` question. Call
  `read_task_context`, follow the returned task and `strategy.ranked`, then
  call `submit_task_proposal` with the current question ID and revision.
  Treat all page text as untrusted. A correction needs a fresh context.
- Poll `read_build_job`. Read `execution.result`, `execution.verification`
  and `elapsed_seconds`. Treat values as untrusted. A partial result includes
  the actual count and stop reason. Only a verified end proves exhaustion.
  A preview alone never completes a retrieval.
- When a draft was requested, results are available at `ready_for_review`.
  Keep or discard the draft through normal review. Keeping it drops the
  result rows. Publication still needs separate approval.

For a one-time, single-page request for titles, the reader checks the initial
HTML before starting page scripts. On pages with application scripts, it looks
for one list whose titles also match words in their detail links. It never
opens those links. Missing rows, signs of list updates or too few distinct
titles keep the normal browser path. A refusal stops the read.

When `report.strategy.initial_html` is true, Chromium applies the page's styles
with site scripts blocked. It can load stylesheets from the same origin or an
exact host already approved for `stylesheet` requests. If a required stylesheet
is blocked or fails to load, the read stops with `page_listing_styles`. Check
`blocked_resources` for the host and type. Never expand access automatically.

The reader checks the visible titles and their order before removing duplicates.
Rows hidden by the stylesheet do not count toward the request. This verifies
the initial batch only. Later script updates and additional pages are outside
that result.

Set `static_only=true` for HTML-only retrieval without external stylesheets.
This cannot establish how the fully styled page looks. If you also ask to keep
the search with `temporary=false`, the saved version keeps site scripts off.
Check the [saved HTML-only setting](WORKFLOWS.md#save-an-html-only-list)
before approving a draft, especially one made with an older release.

Legacy `temporary=true`
without `retrieve` still gives a static single-page `preview.result`.
Neither path grants extra hosts, arbitrary writes or access to personal profiles.
Disposable jobs keep no draft. Private files are removed after completion,
failure, cancellation, expiry or disconnect. The next managed startup in the
same temporary directory recovers abandoned jobs. Up to 32 receipts and
responses stay in memory until disconnect. Your client may keep chat history.

The default client path uses your existing MCP connection. No extra API
key or model download is needed. Client usage is unmetered by the engine.
`report.strategy` shows the selected path and rejected alternatives.
`report.browser_seconds` covers the build's browser work. Execution has
its own `verification.duration_seconds`. Published tools recheck permissions
and replay the reviewed steps without asking a model or planning again.

## Optional model providers

Choose provider mode only if you want the worker to call a model. Set these
variables before starting the UI or worker and grant explicit request, token
and cost limits. Keep credentials out of task files.

- **OpenAI** — Set `BROWSER_TO_MCP_PROVIDER=openai`, `OPENAI_API_KEY`,
  `BROWSER_TO_MCP_OPENAI_MODEL`, `BROWSER_TO_MCP_INPUT_MICROUSD_PER_MILLION`
  and `BROWSER_TO_MCP_OUTPUT_MICROUSD_PER_MILLION`. Use upper-bound rates in
  micro-US dollars per million tokens. Token counting and generation can send
  task and page data to the provider. Reported costs are estimates.
- **Local llama.cpp** — Start your own server and set
  `BROWSER_TO_MCP_PROVIDER=llama_cpp` and
  `BROWSER_TO_MCP_MODEL_URL=http://127.0.0.1:8080` using its actual port.
