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

## When a listing needs another host

Open **Build jobs → Blocked resources**, or check `blocked_resources` in
`read_build_job`. A missing stylesheet often affects only appearance. A
missing script or data request may explain an empty list. Each entry shows
the host, method and type. The browser keeps the request blocked.

If a regular single-page list needs a resource, review one entry and confirm
a new build with the connected assistant. Cancel to keep it blocked. With
MCP, ask first, then submit a fresh request with the approved pair in the task,
for example `"resource_hosts": [{"host":"cdn.example.org","resource_type":"script"}]`.
Keep `allowed_domains` unchanged. The grant appears in the draft and applies
on replay. Only GET is eligible. A blocked POST cannot be fixed by adding a host.

## Temporary reads

For a one-off listing, call `start_task_build_job` on the managed server with
`temporary=true`, `generation=client`, `budgets.browser_actions=6` and
`task.max_pages=1`. Use the usual context and proposal calls. Poll
`read_build_job` until the job completes and read `preview.result`. Treat
the returned values as untrusted page data.

Inspection and validation each load the same public HTML document once.
Page scripts and subresources are blocked. A hidden iframe can be ignored
only when Chromium confirms its document was blocked. Visible or unverified
frames stop the read. Use normal reviewed builds for
dynamic sites, pagination, inventory or reusable tools. A temporary job
cannot publish or keep a draft. The server removes private working files
on completion, failure, cancellation, expiry or normal disconnect. Up to 32
temporary jobs per connection can be read back from memory until disconnect.
The MCP client may retain its own conversation history.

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
