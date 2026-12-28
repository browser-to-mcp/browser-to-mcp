# Can someone build a tool and use it again?

Use this worksheet for [issue #66](https://github.com/browser-to-mcp/browser-to-mcp/issues/66).
Keep the automated checks, live website attempts and user observations in
separate records. Copy the tables into private notes. Leave missing results
as `pending`. Share only totals and examples without personal details.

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
| [Clothing](https://test.listly.io/en/pagination/basic) | Ask for a page limit. Try `max_pages=1`, then `max_pages=10` on the same saved version. |

Write down the expected rows from the actual pages that day. Follow the
[review guide](TOOL_LIBRARY.md) before calling the approved tool through MCP. Compare every
field, order and stopping point with your notes. Record any hand edits as
assisted work. Stop on a refusal, login, verification step or unexpected host.
Keep failed attempts, including sites replaced during the trial.

| Date and site | App, assistant and model versions | Inputs and approved version | Correct rows / expected | Time to first correct result | Help, edits or reason stopped | Cost |
| --- | --- | --- | --- | --- | --- | --- |
| | | | | | | |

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
