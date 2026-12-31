# Can someone build a tool and use it again?

Use this worksheet for [issue #66](https://github.com/browser-to-mcp/browser-to-mcp/issues/66).
Keep the automated checks, live website attempts and user observations in
separate records. Copy the tables into private notes. Leave missing results
as `pending`. Share only totals and examples without personal details.

## Recheck the software locally

From a [development checkout](../AGENTS.md#setup-and-local-development),
choose fresh filenames under the ignored `reports/` directory. Keep the
reports private. The browser tests write local paths, run IDs and traces.

```bash
BROWSER_TO_MCP_RELEASE_REPORT=reports/search.json uv run --locked pytest -q tests/release/test_release_journey.py
BROWSER_TO_MCP_CATALOG_REPORT=reports/catalog.json uv run --locked pytest -q tests/release/test_catalog_journey.py
npm run build
BROWSER_TO_MCP_SAVED_SEARCH_REPORT=reports/saved-search.json npm run test:pack
```

Each of the first two suites uses fixed assistant replies and three local
layouts. Each builds nine times and runs 90 checks. For each layout it tries
a full result, one page and an empty result ten times each. Look at `by_layout`
to find a slow or failed case. `matrix` flags skipped, repeated and unexpected
attempts. Each replay needs a distinct trace, one local browser launch and
zero hosted browser or model requests. Timings cover the MCP call and checks.

The package test uses a fresh private project and a local job board. It
installs the same build under two version labels to simulate an upgrade.
An imported draft must stay invisible to MCP until its three checks pass
and the reviewer approves it. The test compares the selected version before
and after the upgrade, checks the running engine on every restart and
changes the job board between reads. A missing title, refusal or cancellation
must never return earlier rows. Finally, retiring the tool must block its
saved selection immediately and after another restart. Lookup and rejected
selections must leave no new requests or traces.

Check `completed` before using the totals. If a run stops early,
`verified_lifecycle` shows the last verified step. The summary times engine
replay only. These checks do not count as live website reads.

## Check a real assistant on three sites

Use a fresh project for each [permitted, read-only task](../SECURITY.md#browser-access).
Follow [Describe a task](AUTHORING.md#describe-a-task) with a connected assistant
in client mode. This needs no separate model key for the worker. Start from
the request below without importing a starter or supplying page selectors.

> Build a reusable tool for this catalog. List the full product name, displayed
> price and direct product link in page order. Keep different products with
> the same name. Show repeated links only once. Save a draft for review.

| Site | What to try |
| --- | --- |
| [Travel books](https://books.toscrape.com/catalogue/category/books/travel_2/index.html) | Read the fixed category again after restarting. |
| [Laptops](https://testingurl.dev/scraping/ecommerce/category/laptops) | Read the fixed listing again. This [replacement site](https://github.com/browser-to-mcp/browser-to-mcp/pull/85) leaves the original Web Scraper result unresolved. |
| [Clothing](https://test.listly.io/en/pagination/basic) | Try `max_pages=1`, then `max_pages=10` on the same saved version. Listly replaced ScrapingCourse. |

Write down the expected rows from the actual pages that day. Follow the
[review guide](TOOL_LIBRARY.md) before calling the approved tool through MCP. Compare every
field, order and stopping point with your notes. Record any hand edits as
assisted work. Stop on a refusal, login, verification step or unexpected host.
Keep failed attempts, including sites replaced during the trial.

| Date and site | App, assistant and model versions | Inputs and approved version | Correct rows / expected | Time to first correct result | Help, edits or reason stopped | Cost |
| --- | --- | --- | --- | --- | --- | --- |
| | | | | | | |

### Check a temporary first page separately

For a [temporary read](AUTHORING.md#temporary-reads) in client mode, use
`retrieve=true` and omit the count. Request `title`, `price_text` and
`product_url` with `unique_by=product_url`. Use `static_only=true` for books
and laptops. For clothing, allow paging up to ten pages in the draft.
Save the final `read_build_job` JSON object privately. Run the offline check
with the site name `books`, `laptops` or `clothing`.

```bash
uv run --locked python scripts/pilot_listing.py books reports/books.json
```

This compares the executed first page with the [independent answer keys](../tests/fixtures/catalogs/).
It checks every name, price, URL and position. A preview alone fails.
If the site changes, check the page independently and keep the failed
comparison. A match provides no evidence of publication, reuse or later pages.

## Time a willing newcomer

1. Before showing the tool, time the manual task from opening a catalog to
   checking the last cell in a deduplicated sheet of names, prices and links.
2. Time installation separately. Once setup is complete, start a new timer.
   Ask the person to [record a lookup](AUTHORING.md#record-a-book-lookup) and
   call it with the second book. Stop at the first correct title and price.
   Aim for **under ten minutes**. Record help, delays and what to fix if missed.
3. For time saved, compare manual work with a checked tool run on the same
   catalog and pages. Ask what they would use again and why.

| Date | Task, pages and rows | Manual time and errors | Install time | Newcomer time and help | Repeat run time | Time saved and follow-up |
| --- | --- | --- | --- | --- | --- | --- |
| | | | | | | |

### Keep observations private

```bash
uv run --locked python scripts/pilot_observations.py --template reports/observations.json
uv run --locked python scripts/pilot_observations.py reports/observations.json
```

Copy the blank entry once per person with distinct slots `A`, `B` and `C`.
Set `consent` to true only after they agree. Leave unknowns as `null`.
Never enter a name, contact details or page content.

- Record times in seconds and repeat cost in millionths of a US dollar.
  Use zero only for a confirmed zero charge. Set `delay` to `none`, `setup`,
  `instructions`, `browser`, `verification` or `other`.
- Count time saved only if `manual_first`, `verified_same_task` and
  `repeat_correct` are all true. Record failed runs and costs too.
- In `real_use_days`, list day numbers from 1 through `days_observed`.
  Count each day once. Use `[]` for confirmed no use. The summary keeps
  repeat use pending until all three people finish 14 days.

## Decide what to do next

Use the [original pilot targets](https://github.com/browser-to-mcp/browser-to-mcp/blob/403857e26e9523cbd48bee5da6c6a33739bc1638/docs/THREE_SITE_PILOT.md).

- **Controlled checks.** Record successful builds out of nine and how many
  reached a correct result within ten minutes. Aim for eight of nine on each.
  Record correct calls out of 90, failures, median time and 95th percentile.
  Aim for 90 correct and a 95th percentile of at most ten seconds.
- **Costs.** Record model, tokens, dated rates and charges per attempt, including
  failures. Aim for at most US$1 per build and US$0.01 per replay. Record browser
  time separately. Unknown client charges stay `unknown` even with no worker
  model calls.
- **Repeat use.** With consent, count days of real use for each of three people
  over 14 days. Aim for at least two using the tool on three separate days each.
  Exclude practice runs. With fewer than three participants, leave this pending.

Record a decision to continue, change the task or pause. Include the reason,
any unanswered questions and the next check.
