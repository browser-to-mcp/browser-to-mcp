"""Independent comparisons keep JSON types, row order and the reviewed identity key."""

from decimal import Decimal

from browser_to_mcp.structured_outputs import OutputValidationError


def difference(actual, expected, path="outputs"):
    """Locate the first mismatch without copying a value into diagnostics."""
    if type(actual) is not type(expected):
        return path
    if isinstance(actual, dict):
        if actual.keys() != expected.keys():
            return path
        children = ((actual[key], expected[key], f"{path}.{key}") for key in expected)
    elif isinstance(actual, list):
        if len(actual) != len(expected):
            return path
        children = ((a, e, f"{path}.{i}") for i, (a, e) in enumerate(zip(actual, expected)))
    else:
        return None if actual == expected else path
    for a, e, p in children:
        found = difference(a, e, p)
        if found:
            return found
    return None


def verify_inventory(outputs, inputs):
    """Check the final, typed public rows independently of the penny-based collector."""
    products = outputs["result"]
    status = outputs["collection"]
    if (
        not status["complete"]
        or status["stop_reason"] != "end"
        or len(products) != status["unique_upcs"]
        or len({row["upc"] for row in products}) != len(products)
    ):
        raise OutputValidationError("outputs.collection", "Unverified inventory coverage.")
    ceiling = Decimal(str(inputs["max_price"]))
    matches = [
        row
        for row in products
        if Decimal(str(row["price_incl_tax"])) <= ceiling
        and row["stock"] >= inputs["min_stock"]
        and row["rating"] >= inputs["min_rating"]
    ]
    matches.sort(key=lambda row: (row["price_incl_tax"], -row["rating"], row["upc"]))
    mismatch = difference(outputs["filtered"], matches, "outputs.filtered")
    if mismatch:
        raise OutputValidationError(mismatch, "Filtered records or ranking disagree.")
