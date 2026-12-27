"""Constrain every discovered destination to the reviewed origin and directories."""

from urllib.parse import urlsplit

from browser_to_mcp.browser_policy import safe_url
from browser_to_mcp.paging import PagingPermissionError
from browser_to_mcp.structured_outputs import OutputValidationError


def in_directory(start, url, prefix):
    if not safe_url(url) or len(url) > 4096:
        return False
    base, target = urlsplit(start), urlsplit(url)
    return (
        (base.scheme, base.netloc) == (target.scheme, target.netloc)
        and target.path.startswith(prefix)
        and not target.fragment
        and not target.query
        and "%" not in target.path
        and not any(part in {".", ".."} for part in target.path.split("/"))
    )


def allowed(start, url, scope, *, product=False):
    prefix = scope.product_path_prefix if product else scope.category_path_prefix
    return in_directory(start, url, prefix) and not (
        product and urlsplit(url).path.startswith(scope.category_path_prefix)
    )


def select_categories(rows, start, scope, names):
    selected = {}
    for row in rows:
        name, url = row["name"], row["url"]
        if name not in names:
            continue
        if not allowed(start, url, scope):
            raise PagingPermissionError("outputs.categories.url", "Unapproved category link.")
        if name in selected and selected[name] != url or url == start:
            raise OutputValidationError("outputs.categories", "Ambiguous or cyclic category link.")
        selected[name] = url
    if len(set(selected.values())) != len(names):
        raise OutputValidationError(
            "outputs.categories", "A requested category is missing or ambiguous."
        )
    return [{"name": name, "url": url} for name, url in selected.items()]
