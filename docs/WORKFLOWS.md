# Write a workflow

After [setup](../README.md#quickstart), copy a [working example](../workflows/)
into a separate folder. Set a unique tool name and list only the
[hosts you need](../SECURITY.md#browser-access) in `permissions.allowed_domains`.

## Compatibility and migration

Existing YAML needs no edits. Keep the original version to replay an already
reviewed tool. To change its behavior, make a new draft, raise its version,
run `validate` and replay it on known data. Compare field types, ordering,
stop reasons and allowed hosts before reviewing the new version for publication.

| Step or option | What to supply | Effect and limit |
| --- | --- | --- |
| `goto` | A public URL on a declared host | Opens one page. Only path segments and query values accept inputs. |
| `wait_for_text`, `extract_text` | Visible text or a selector | Waits within the step timeout or reads one declared scalar. |
| Existing `fill`, `click`, `press` | Reviewed target and value or key | Existing browser behavior and read-only request checks apply. |
| `fill`, `select`, `click` with `search` | Fixed page, control ID and values or label | Changes a search on that page. No form submission or document navigation. |
| `extract_records` | Results area, row and field selectors | Reads an object or array. Validates types, empty markers and duplicates. |
| [`record.details`](#read-details-from-listing-links) | A unique link, path, visit limit and fields | Adds fields from one public HTML page per distinct link. |
| `paging` | Next link, scroll or Load more and finite budgets | Returns ordered rows plus a status object. Optional filters run before counting distinct records. |
| `for_each` | Approved categories, listing and detail selectors | Visits bounded detail pages, checks UPCs, filters, ranks and totals inventory. |
| `download` | Existing explicit download grant | Returns a filename. Unavailable in reviewed searches. |
| `http` | Reviewed public lookup | A single item may use one browser fallback. An [independent listing](#read-a-public-json-listing) uses one GET only. |

The builder can observe visible controls and suggest a way to advance.
Only the reviewed workflow determines what replay can do. The CLI and MCP
use the same engine. Both enforce the declared limits and reject workflow step
retries, unknown steps, uploads and script instructions.

### Temporary listing failures

The routed engine can repeat the first anonymous page GET or the first reviewed JSON
GET in a dynamic listing. It keeps the same browser and request budget. A
temporary connection or gateway failure allows up to three attempts, with
waits of 2 and 5 seconds. A rate limit needs a valid `Retry-After`. The engine
stops if the wait exceeds 10 seconds or cannot fit the remaining time.

For dynamic listings without `feed_only`, a first 403 can be rechecked once
only when the response has a single unambiguous zero length, no body and
no restriction signals. A denial message or login prompt stops the
read. The engine never repeats a workflow step, form submission, POST,
detail visit or model call to recover a failed GET. HTML-only reads still
fetch the page once. On a final 403 the diagnostic reports which request
failed, how many attempts ran and why retries stopped.

### Disposable static listings

An eligible single-page, fixed public HTTPS listing with `static_only=true`
uses one native Chromium document GET. This requires one exact host, no
extra resources, frame grants, details, inputs or feed. The browser blocks
subresources, redirects and site scripts. A page can load without usable
jobs. Check execution evidence before interpreting the result.

## Inputs and outputs

- For URL inputs, put `{{item}}` in a whole URL path segment or query
  value. Pass plain text. The runner encodes it once.
- Give each step an ID, timeout and safety settings. Use `risk: read_only`,
  `idempotency: safe`, `retry: none` and `confirmation: never`.
- Match each output name to the ID of its extraction step. All outputs are
  required. Add a success assertion and run `validate` before replay.
- Use `extract_text` for individual values. Integers, finite numbers and
  lowercase `true` or `false` must parse as JSON literals. Keep formatted
  prices such as **£12.50** as strings. Blank text fails.

<details>
<summary>Example YAML for four typed outputs</summary>

Replace the illustrative URL, host and selectors with ones you have reviewed.

```yaml
name: catalog_lookup
description: Return the title, stock, price, and availability shown on a reviewed page.
version: 1
risk: read_only
manifest:
  version: 1
permissions:
  allowed_domains: [example.com]
inputs:
  item:
    type: string
steps:
  - id: open
    action: goto
    url: "https://example.com/catalog/{{item}}"
    timeout_seconds: 30
    risk: read_only
    idempotency: safe
    retry: none
    confirmation: never
  - id: title
    action: extract_text
    selector: "#product-title"
    timeout_seconds: 30
    risk: read_only
    idempotency: safe
    retry: none
    confirmation: never
  - id: stock_count
    action: extract_text
    selector: "#stock-count"
    timeout_seconds: 30
    risk: read_only
    idempotency: safe
    retry: none
    confirmation: never
  - id: price
    action: extract_text
    selector: "#price"
    timeout_seconds: 30
    risk: read_only
    idempotency: safe
    retry: none
    confirmation: never
  - id: available
    action: extract_text
    selector: "#available"
    timeout_seconds: 30
    risk: read_only
    idempotency: safe
    retry: none
    confirmation: never
outputs:
  title:
    type: string
  stock_count:
    type: integer
  price:
    type: number
  available:
    type: boolean
success:
  - id: stock_present
    assertion: output_not_empty
    field: stock_count
  - id: availability_present
    assertion: output_not_empty
    field: available
```

</details>

## Try HTTP first

For the four-output example above, add this top-level block alongside
`steps` after reviewing the public endpoint and the browser page.

```yaml
http:
  url: "https://api.example.com/books/{{item}}"
  fields:
    title: name
    stock_count: qty
    price: cost
    available: inStock
  timeout_seconds: 3
  total_timeout_seconds: 20
```

Each field maps an output name to a top-level JSON key. The caller still
supplies only `item`. Bind every input in the URL, using required,
non-sensitive inputs. Keep the host in `allowed_domains`. Use a public
HTTPS endpoint that returns one JSON object under 256 KiB. Pagination,
inventory loops and downloads are outside this option.

The same output types and success checks apply to both methods. JSON numbers
and booleans must be native values. Both `0` and `false` count. An array can
contain one record or `[]` when the workflow explicitly allows empty results.

A refused TCP connection before the API replies, an HTTP timeout, invalid
JSON or a failed output check triggers one browser attempt if time remains.
The browser starts from scratch. DNS and TLS failures stop the run. The total includes
browser startup. A shorter caller deadline takes precedence. Redirects,
access restrictions and explicit API errors stop the run, even when the
server returns HTTP 200. If a response stalls after a login or rate-limit
message, the runner stops without launching the browser.

Review the endpoint and mapping with `browser-to-mcp dry-run catalog.yaml`.
Run `browser-to-mcp replay catalog.yaml --input item=book-42` against your
reviewed site. The trace lists `attempts` with timings and outcomes, plus
`final_method` on success. To switch back to browser-only replay, remove
`http`. Re-test and approve any changed library version before publishing.

Run `uv run python tests/http_lookup/benchmark.py` for a local comparison
using fictional books. It measures replay time and browser launches for
browser-only runs, complete JSON replies and replies missing the price.

## Read a public JSON listing

Use a separate local workflow only when the provider permits direct anonymous
access to this exact HTTPS endpoint. A browser listing, a `read_profile` and a
page refusal grant no such permission. This mode never opens a page and cannot
run as a fallback. Review the URL, fields and limits with
`browser-to-mcp dry-run catalog.yaml` before replay.

```yaml
name: public_catalog
description: Read one response from a public catalog.
version: 1
manifest: {version: 1}
risk: read_only
permissions: {allowed_domains: [api.example.org]}
inputs: {}
steps: []
http:
  listing_only: true
  url: https://api.example.org/catalog
  fields: {books: items}
  timeout_seconds: 3
  total_timeout_seconds: 5
outputs:
  books:
    type: array
    max_items: 50
    items:
      properties:
        title: {type: string}
        qty: {type: integer}
success:
  - {id: rows, assertion: output_matches_schema, field: books}
```

The example expects `{"items":[{"title":"Maps","qty":12}]}` with the
`application/json` media type. Each row must exactly match the declared fields.
Rows stay in response order, including duplicates. Empty lists, invalid rows,
over-limit responses (256 KiB or the reviewed row limit), redirects and access
denials fail the entire run. No retries, credentials, browser steps or paging
are available. The result covers only that response. It cannot establish that
the provider has no more records.

The usual independent evaluation and approval still apply before publication.
Use a controlled service for empty and changed-response checks. HTML fixtures
cannot test a JSON endpoint.

### Select fields and inputs for one JSON response

The original fixed listing above still requires exact fields. To review a
finite set of endpoints, declare one required public string input and give
each choice a label. To select just a few fields, add a projection. In the
example above, replace the `inputs` and `http` sections with these two sections.

```yaml
inputs:
  shelf: {type: string}
http:
  listing_only: true
  url: https://api.example.org/{{shop}}/items?group={{group}}
  choices:
    paper: {shop: books, group: "1"}
    maps: {shop: travel, group: "2"}
  fields: {books: collection.items}
  projection:
    columns: {title: "data[].label", qty: stock}
    require: {group: "{{group}}", draft: false}
    duplicates: deduplicate
    unique_by: title
  timeout_seconds: 2
  total_timeout_seconds: 5
```

For `shelf=paper`, the sole request is to `/books/items?group=1`. The caller
chooses a label. Only reviewed bindings can supply path segments or query
values. Review all endpoints, columns and conditions before enabling the
version. Each label and value must be a simple token of up to 128 characters.
Up to 50 labels are supported. All choices use the same exact HTTPS host.
In the dashboard, **Run tool** offers the reviewed labels in a dropdown.
Choose a label before running. The endpoint bindings stay in the workflow.

This response produces one book with title `Maps` and quantity 4.

```json
{"collection":{"items":[{"data":[{"label":"Maps"}],"stock":4,"group":1,"draft":false}]}}
```

With a projection, use `$` for a root array or the current scalar item.
A dot selects an object key. A trailing `[]` unwraps exactly one item.
Paths have up to eight parts. All required conditions must match every row,
including duplicates. A placeholder compares against the reviewed binding
as text or its matching integer representation. Literal checks are type exact.
A mismatch stops the entire read. No response value can trigger another GET.

The default duplicate rule is `keep`. Use `reject` to reject repeats, or
`deduplicate` to keep the first identical projected row in source order.
Choose a stable, non-nullable `unique_by` field when available. Different
values for the same identity fail either check. The row limit applies before
deduplication. The 256 KiB response limit and anonymous GET policy still apply.
The verification report counts inspected rows before deduplication and
returned rows afterward. A conflicting identity fails the entire read.

## Save an HTML-only list

To read a list and keep a private draft, request `retrieve=true`,
`static_only=true` and `temporary=false`. Without the last option, a
one-time read leaves no draft. Review and test the draft before publishing.

For a simple list, check for `static_only: true` under `permissions`. Each
run loads the approved page again. Site scripts stay off. The browser
does not fetch stylesheets, images, frames or job links. If the page
needs JavaScript to show the jobs, the tool cannot verify them this way.
By default the page is fixed. Extra resource hosts, feeds and paging stay
disabled. A hand-authored listing may instead declare one required public
string input with `page_choices`, for example
`topic: {type: string, page_choices: [Trees, Birds]}`. Use it once in the
initial URL, such as `https://docs.example.org/guide/{{topic}}`. Each choice
must be a simple token. Review every resulting HTTPS URL on one exact host.
A call loads only the chosen page. The dashboard lists the allowed choices
and leaves the selection blank until you pick one.

For an index of sections, select heading rows such as `h2` and use
`{selector: a, source: href, path_prefix: /guide/, heading_link: true}`
for a required string field. Each anchor must point to its own heading's
unique ID in the current document. This preserves the fragment without
visiting the link. Ordinary href fields still drop fragments. Call this
tool by its reviewed name. Task lookup cannot specify heading semantics.

Lists that also visit detail pages keep their existing
`record.details.static_listing` setting instead.

Older plain lists may have lost the setting when saved. The app asks
you to rebuild a draft if the original request said HTML only and the
draft has no such restriction. A standalone file or published version
without the setting cannot tell us what you originally asked for.
If you need scripts off, retire that version, restart the server and
rebuild and review the search before using it again.

## Read details from listing links

For example, a job board shows the title and link on each card but puts the
description and pay on the job page. Declare all four output fields. Set
`unique_by` to `url` and give that field `link_path_prefix: /jobs/`.
Add this rule to the builder task.

```json
{"details":{"link":"url","path":"/jobs/*","max_visits":20,"fields":["description","pay"]}}
```

The builder samples one matching link. In the proposal, keep title and URL
selectors in `record.fields`. Use the sample to fill in `record.details`.

```yaml
details:
  link: url
  path: /jobs/*
  max_visits: 20
  fields:
    description: {selector: "#role", normalize_whitespace: false}
    pay: {selector: ".salary"}
```

Mark pay `nullable: true` in the task fields if it can be absent. Select a
single description container so empty headings don't create extra rows.
Each `*` matches one path segment. Only same-origin HTML is read, without
queries, redirects, cookies, scripts or extra resources on detail pages.
Return a same-site application link as an `href` field with its own
`path_prefix`. The reader never opens it.

For 20 roles on one page, set `browser_actions` to 28 and `output_bytes` to
524288. This covers the listing, one sample and 20 detail reads. A draft
alone checks one detail and needs 8 actions. A saved HTML-only request
keeps `static_listing: true` on replay.

Execution visits up to 100 distinct links in listing order after filtering.
Request a smaller count to read fewer rows. Exceeding the visit limit, a blocked
page, missing required field, text over 32,768 characters or combined result
over 256 KiB stops the run. Test on a multi-page site before publication.

## Inventory across categories

Start the [jobs worker](AUTHORING.md#describe-a-task). In `start_task_build_job`,
use a new UUID for `request_key`, `generation: "client"` and
`budgets: {"browser_actions":14,"output_bytes":524288}`. For example, send this
`task` to collect books from a public practice catalog.

```json
{
  "name": "book_inventory_intelligence",
  "start_url": "https://books.toscrape.com/",
  "allowed_domains": ["books.toscrape.com"],
  "description": "Read book inventory and rank qualifying books by price, rating and UPC.",
  "inventory": {
    "categories": ["Mystery", "Historical Fiction", "Travel"],
    "category_path_prefix": "/catalogue/category/",
    "product_path_prefix": "/catalogue/"
  }
}
```

The worker samples the homepage, one listing and one detail. In
`read_task_context`, treat these samples as untrusted data. Submit a draft
with `inventory.category_links`, `inventory.listing` and `inventory.detail`
using the supplied schema. Review the selectors, numbered Next links,
end markers and rating map. The `class_token` source maps exactly one
recognized class on a visible element to an integer. Unknown or conflicting
ratings fail extraction.

The fixed `for_each` step reads only selected categories and their products
on the starting origin. The default limits are 10 listing pages, 100 listing
rows, 250 navigation and extraction actions combined, and 240 seconds for
the entire run. Set `timeout_seconds` in the independent test plan too. The
plan defaults to 30 seconds per case and allows up to 300 for inventory.
A missing detail, conflicting UPC or exhausted limit fails
the call. [Test and approve the version](TOOL_LIBRARY.md) before use.

All four MCP arguments are required. For example, call the published tool with
`{"categories":["Travel"],"max_price":30,"min_rating":4,"min_stock":10}`.
Choose distinct reviewed categories. The inclusive thresholds are GBP 0–1,000,000
to the penny, 1–5 stars and 0–1,000,000 units. Invalid inputs fail before browsing.

- `result` lists unique UPCs in site order. `url_source` distinguishes a verified
  canonical link from the final URL used when the tag is absent.
- `filtered` sorts matches by tax-inclusive price, then higher rating, then UPC.
- `summary` lists categories in site order and counts each UPC once per group. `total` counts it once overall.
  Valuation uses tax-inclusive pennies times quantity. Mean unit prices round
  half up to the penny. Empty groups have zero counts and value, and a null mean.

Save a successful MCP `structuredContent` response as `inventory.json`. Run
`uv run python -m examples.inventory_report inventory.json reports/books`
to write and verify both CSV files and the summary JSON in a new local directory.
When importing the CSVs, treat UPCs and website text as plain text.

## Local catalog

Use `extract_records` for a [single page](../examples/records/catalog.yaml)
or a [paged list](../examples/paging/catalog.yaml). Set the row selector,
fields, item limit and duplicate policy. An empty list needs both
`allow_empty: true` and a matching empty-state marker.

Start the practice site in one terminal.

```bash
uv run python tests/paging/paging_site.py --port 8767
```

In another terminal, validate and run the paged workflow.

```bash
uv run browser-to-mcp validate examples/paging/catalog.yaml
uv run browser-to-mcp replay examples/paging/catalog.yaml --input case=full
```

| Input | Expected result |
| --- | --- |
| `full` | Two pages. Blue Notebook (£12.50), Green Notebook (£0.00), Red Notebook (£9.75), in order. The repeated green product URL appears once. |
| `single` | The same three rows on one page. |
| `empty` | One page with an explicit empty marker and no rows. |
| `broken` | The first row lacks a price. Extraction fails at `outputs.products.0.price_text`. |

Check `collection.complete` even on success. The summary also reports
`pages_read` and `stop_reason`. A page limit can leave valid partial results.
Setting `max_pages_input: max_pages` in a task lets callers lower the reviewed
limit. A broken page fails the call without returning a partial list.

Leave the site running to [test and publish](TOOL_LIBRARY.md), or stop it with Ctrl+C.

## Search controls on a single page

For a search that updates in place, start with one fixed `goto`. Use the
same URL on each control, including the path and query. The following
step uses an input declared as `region: {type: string}`.

```yaml
- id: choose_region
  action: select
  selector: "#region"
  value: "{{region}}"
  search:
    url: https://example.com/jobs
    values: [North, South]
  timeout_seconds: 5
  risk: read_only
  idempotency: safe
  retry: none
  confirmation: never
```

Use `fill` for a search input or text input with the searchbox role.
Use `select` for a single-choice menu. Bind a literal or one required public
string input to a list of up to 50 approved values. For `click`, omit
`value` and replace `values` with the exact `label` of a button such as
`Search`, `Find`, `Filter`, `Apply filters` or `Show results`.

Use a unique, visible, enabled ID outside forms. Follow the controls with a
wait or a fixed extraction step. Keep the plan within 20 steps. Controls
cannot be mixed with unreviewed interactions, new navigation, paging,
frame reads, downloads or a separate network lookup.

## Reviewed public searches

For a regular array task with no URL inputs or extra grants, the builder checks
the exact page against the [bundled rule](../src/browser_to_mcp/knowledge/micro1.json) and local approvals.
It pins a matching rule in `permissions.read_profile`. Use `dry-run` to see
its hosts and methods. A changed rule requires a fresh build and review.

The first rule covers [Micro1 expert roles](https://www.micro1.ai/experts/opportunities).
Its [listing code](https://github.com/sahil-micro1/static-website/blob/19cd2b3e2a877943d57b8d46988f8ddebe11f698/src/experts/opportunities.js#L212-L225)
requests 18 jobs at a time. Include the full title as text from `.jobs_name`.
The output field can be named `title`, `name` or `role`. Preview and replay
check these values against the search response in display order.
Use a scroll task with a stable unique key and
call it with `{"count":20}` for the first 20 distinct results. Check
`collection.stop_reason`. Reaching the requested count proves only a subset.

### Read titles in feed order

To create a draft without writing YAML, use the
[title feed option in the builder](AUTHORING.md#build-a-draft-for-distinct-titles-from-a-reviewed-feed).

For a fixed single-page listing, set `permissions.feed_only: true` alongside
`permissions.read_profile` to read one approved public JSON GET directly.
The profile must have no scripts. Declare only a string field named `title`
with the reviewed text selector. Leave inputs, paging and detail reads out.

The engine checks the exact HTML page first with site scripts disabled.
For one reviewed cross-origin HTTPS fetch on standard ports, Chromium now
sends both GETs from one isolated page. The engine checks the destination
and approval before releasing each request and intercepts responses before
redirects. Only the engine receives the JSON, limited to 2 MiB. Each GET
runs at most once. A refusal never triggers another transport. Check
`metadata.feed_transport` in the trace for `chromium`. Other feed profiles
retain the separate request client, reported as `isolated_http`.

Only a verified page can start the feed request. The check for login,
verification and automatic redirects has three seconds before the read
and three seconds before releasing the result. A timeout
(`page_check_timeout`) or incomplete check (`page_check_failed`) stops the run.
A 403 on either request ends the run. The error tells you whether the page
or the feed refused access, how many times the engine tried and whether it
could confirm an empty response. An explicit verification request appears as
`verification_required`. If the cause is unclear, it says `unknown`.
The error leaves out response text and header values. The feed receives no
cookies. Redirects and missing cross-origin permission stop the read.

Check `verification.result.evidence` for `feed_order` if your output is named
`result`. This confirms titles in the order the feed returned them. It cannot
verify screen order, distinct job identities or full coverage. A reviewer can
[test and approve the titles in feed order](TOOL_LIBRARY.md#check-a-title-feed).
The result stays partial after approval. Omit the option for normal page reads.

### Review a new listing locally

Copy the bundled version 1 JSON file. Verify the operation from the site's public
documentation or source. A familiar name or a successful request proves nothing
about side effects. If you cannot confirm a public read, stop.

- Set the exact HTTPS page and the URL and SHA-256 of each required script.
- List requests in order. Use `public_get` without a body, `documented_search`
  with a fixed JSON search body, or `graphql_query` with one named query and
  fixed variables. The latter two use POST. Only a whole query value `{page}`
  can vary, from 1 through `pages` (50 requests maximum). Each reviewed GET
  accepts up to 2 MiB of JSON. Scripts and POST responses keep their 1 MiB limit.
- Set the response path, title key, visible title selector, batch size and optional
  total key. Test multiple batches, duplicates and blocked writes on local fixtures.
  Never include credentials, headers or captured traffic.

```sh
browser-to-mcp profiles review roles.json
browser-to-mcp profiles approve roles.json --key '<key printed by review>'
browser-to-mcp profiles remove roles.json --key '<same key>'
```

Review shows the exact changes offline. Confirm an approval once in your terminal.
The private runtime stores a copy under `listing-profiles/` for that page.
MCP proposals cannot approve rules. Editing the original file has no effect.
To roll back, approve the previous file again or remove the override to restore
the bundled rule, if any. Different permissions invalidate the old workflow.
Rebuild and review it before reuse. Jobs report ordered dependency events
without request bodies, headers or paths.

## Read a requested number of results

For a public listing that appends or reuses rows, the caller chooses how many unique
results to return. For example, with 20 jobs per batch the same reviewed
tool can handle these requests.

| User request | Tool arguments | Behaviour |
| --- | --- | --- |
| Show remote jobs | `{}` | Read the first batch only. |
| Find 10 remote jobs | `{"count":10}` | Return the first 10 without advancing. |
| Find 50 remote jobs | `{"count":50}` | Read three batches and return 50 distinct jobs if available. |
| Find 500 remote jobs | `{"count":500}` | Continue until 500, a verified end, or a safety limit. |

For `start_task_build_job`, set `task.paging_mode` to `scroll` or `load_more`
and `unique_by` to a stable field such as the job URL. The builder adds the
optional integer input `count`. Leave it out of the task's URL bindings.
The first-page preview never scrolls or clicks.

In a hand-written workflow, declare `count: {type: integer, required: false}`
under `inputs`. Use one `goto` followed by one `extract_records` with
`duplicates: deduplicate`, a unique key and the usual collection status output.
For example, use this block on the extraction step.

```yaml
paging:
  mode: load_more
  next_selector: button.more
  end_selector: .end
  max_pages: 50
  timeout_seconds: 120
  status_output: collection
```

For document scrolling, use `mode: scroll` and omit `next_selector`. Button
mode requires one visible, enabled `<button type="button">` outside forms
labelled “Load more”, “Show more” or “View more”, optionally followed by
“jobs”, “products”, “items” or “results”. The browser stays on the original
URL. The read-only request policy still applies.

The builder defaults to 500 results, 50 batches including the initial one,
and 120 seconds. A reviewed workflow can set smaller limits. Requests over
the declared row limit fail before navigation. The 256 KiB record budget
still applies. The reader checks at most 1,000 rows in an in-place listing.

### Choose the right list and controls

Check the pagination hints in `untrusted_page.observation`. If several
controls match, narrow the scope before running the workflow.

- Set `control_scope` to a shared ancestor of the list, its buttons and its end
  marker. For a row of numbered links, use `numbered: true` and select the
  whole group with `next_selector`. Only the next number and reviewed URL qualify.
- In scroll mode, use `container_selector` for a specific scrolling panel.
  The reader can also detect a shared scroll area inside the list.
- When a site reuses the same cards, the next batch must overlap the last
  one in order or provide consecutive one-based positions. The reader checks
  `aria-posinset` automatically. Set `position_attribute` for `aria-rowindex`
  or a reviewed `data-*` attribute. A gap fails the read.
- Use `filters: [{field: city, op: contains, value: North}]` inside
  `paging`, or set `task.filters` on a paged build. All conditions must match.
  Use `eq` for exact typed values, `contains` for case-insensitive text,
  and `gte` or `lte` for numbers. A missing optional value never matches.
  The first qualifying row for each key keeps its place. Conflicting values
  for a qualifying key stop the read.

Check `collection.stop_reason`. `first_page` means no count was requested.
`requested_count` means the requested size was reached. Only a visible
`end_selector` with no omitted results proves `complete: true`. Omit the
selector if unknown. Publication still requires a verified multi-page end.
Page and record limits return incomplete results. Stalls, unsafe controls
and conflicting records fail the call.

### Resume a reviewed listing

To opt in, set `paging.continuation: true` on a two-step listing and declare
the optional integer `count`. Add `cursor: {type: string, required: false,
sensitive: true}` under `inputs`. Add `next_cursor: {type: string, nullable:
true, sensitive: true}` to the status object's properties. Existing numbered
workflows still traverse their declared pages. With continuation enabled,
omitting `count` reads only the first batch.

Call the tool with `{"count": 10}`. If the status contains a non-null
`next_cursor`, repeat the same arguments and pass its value as `cursor`.
The server checks the signature, tool version, inputs, permissions and
15-minute expiry before opening a page. It rereads earlier batches within
the same limits and refuses changed data. A null cursor can also mean a
limit was reached. Check `complete` for proof of the end.

Cursors contain no URLs or row values. By default they work in one running
MCP server. For separate CLI processes, supply the same private, randomly
generated 32-byte hex key through `BROWSER_TO_MCP_CURSOR_KEY`. Keep it out
of workflows and logs. Rotating the key invalidates outstanding cursors.
Disposable job reads create no cursor or saved state.

## Check what a run verified

For record workflows, read `verification` in CLI results and traces,
`_meta.verification` in MCP responses, or `report.verification` on a
checked build job. Each entry describes one output. The dashboard shows
the same evidence alongside the rows.

- A `preview` checks the draft against a sample or first batch.
  `request_satisfied` and `source_exhausted` remain unknown.
  A failed preview keeps its stop reason and cannot count as evaluation evidence.
- For an execution, compare `inspected`, `unique_records` and `returned`.
  Uniqueness follows the workflow's key. Two URLs can share a title.
  `max_items` sets a ceiling. Only a supplied `count` requests that many rows.
- If 18 rows yield 17 distinct titles and the caller requested 20, check
  `stop_reason`. At a safety limit, coverage remains incomplete. At a
  verified end, all 17 were found. Returning 20 can satisfy the request
  without exhausting the source.
- Compare `valid_matches` with `inspected` to see how many rows passed
  filters. A `source_changed` report means the order or earlier data changed.
  `stalled` means no forward progress, `ambiguous` means conflicting controls
  and `deadline` means time ran out.
- A blocked page or missing markup cannot verify zero results. Check the
  error and `evidence`. A null field means the run could not establish it.

The builder samples visible content and checks for changes, busy indicators
and missing data within a time limit. It reserves space for
`untrusted_page.observation` within the 64 KiB limit. If complete samples
and their evidence cannot fit, the builder reports `page_too_large`.
After navigation it discards stale references and retries inspection once.

If the page has several lists, set `area` to the container of the list you
want and make `record.rows` match every row in it. For a large list, the
builder may show only a few examples. It checks the full group during
preview. A selector that matches just those examples, or a change in the
row count between inspection and preview, can cause `listing_incomplete`.
Check the container and row selector, then inspect the page again if it changed.

### Listings inside open components

Some sites put each job card inside a web component. The builder marks
visible hosts with `open_root: true`. Use `>>>` to enter one open root at
a time. In this `extract_records` fragment, the board contains the list,
and each card contains its own title.

```yaml
selector: "job-board >>> #jobs"
record:
  rows: "job-card"
  fields:
    title:
      selector: ":scope >>> .title"
```

`:scope` starts at the current row. Each host must match exactly once
and be visible. Use simple tags, IDs, classes or attribute selectors on
each side of `>>>`. The same syntax works for empty markers and paging
controls. Ordinary CSS keeps its existing meaning.

The reader follows assigned slots in display order and checks the path
again after each update. A scrolling list can use a shared scroll area
inside the results. Each scan allows up to eight nested roots, 512 roots
in total and 25,000 visited nodes within the run deadline.

A missing, ambiguous or closed host leaves the result unverified. Check
the path against a fresh observation. Only a visible reviewed empty marker
can establish an empty list. Entering a component grants no frame access.

### Listings inside frames

By default, the browser blocks embedded pages, including ones on the same
site. The engine checks where each frame sits. A separate chat widget can
stay blocked while the listing runs. A hidden frame inside the rows can
still affect the answer. Blank frames get a short wait and another check.

For a disposable HTML-only listing, the engine can keep rows that appear
before a single visible inline frame (`srcdoc`). Every selected row must
come before the frame in the page structure and sit entirely above it on
screen. The result is marked partial. The engine never reads the frame or
uses a blocked frame to conclude that a listing is empty.

If a public frame contains results, review its exact location once. Put
`frame_reads` on the task, or under `permissions` in the saved workflow.
For example, this lets the listing read one embedded job board.

```yaml
permissions:
  allowed_domains: [careers.example.org]
  frame_reads:
    - parent_url: https://careers.example.org/jobs
      selector: iframe#openings
      url: https://board.example.org/open
```

Use fixed public HTTPS URLs, including the path and query. The selector
must match exactly one visible frame. Use `iframe`, `iframe#id` or
`iframe.class`. Each nested frame needs its own rule with the previous
child URL as its parent. The proposal cannot add grants. Changing a URL
requires a new review. Existing workflows gain no access.

- Use an array listing with a fixed starting page. In-place scrolling and
  Load more can advance the parent. Use the same row and field selectors
  for each document. The parent area must include the frame. Inside each
  child, selectors start at `body`.
- Each approved child gets a separate public GET. Its HTML renders in an
  offline, script-disabled context with no shared cookies, credentials or
  extra resources. Redirects, login checks, downloads and payment pages
  stop the read. Static-only requests and legacy temporary previews do
  not support child reads.
- Allow one extra browser action per child per inspection, preview and
  execution batch. Each browser session allows three levels, eight child
  requests, 32 frame observations and 1 MiB of child HTML. Each child
  has 3 seconds and 256 KiB within a shared 10-second read budget.
- Inspection, preview and execution check the frame again. Rows merge
  in verified display order before applying the usual duplicate and
  count rules. If a disposable single-page read proves 17 jobs precede a
  blocked frame, it can return those 17 as partial. An unread frame above
  the jobs makes the first results uncertain. A missing frame cannot
  prove an empty listing.

Check `read_build_job.frames` or the replay verification report for the
stage, relationship, decision and, when known, host and trigger. Record
`page_frame` separately from a main-page access denial in benchmarks.
Use `execution.verification` to decide whether the request was satisfied.
