# Write a workflow

After [setup](../README.md#quickstart), copy a [working example](../workflows/)
into a separate folder. Set a unique tool name and list only the
[hosts you need](../SECURITY.md#browser-access) in `permissions.allowed_domains`.

## Inputs and outputs

- Declare each input and put `{{item}}` in a whole URL path segment or query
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
