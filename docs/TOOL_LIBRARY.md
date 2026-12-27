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
client after publishing, rolling back or retiring a version. A running server
keeps the versions it loaded at startup.

Use `library history TOOL_ID` to inspect changes. See `library rollback --help`
to restore an approved version or `library retire --help` to withdraw a tool.

For [fixed catalogs](../examples/catalog/), a server can group compatible
published workflows under `collect_catalog`. For example, after separately
reviewing and publishing `travel_books`, add `--catalog books=travel_books`
to the library server and call it with `{"catalog":"books","max_pages":1}`.
