"""Normalize public detail fields and compute inventory in integer pennies."""

import re
from decimal import ROUND_HALF_UP, Decimal

from browser_to_mcp.structured_outputs import OutputValidationError


def pennies(value: str, path: str) -> int:
    match = re.fullmatch(r"£\s*([0-9]{1,6})\.([0-9]{2})", value)
    if not match:
        raise OutputValidationError(path, "Expected a GBP amount with exactly two decimals.")
    return int(match[1]) * 100 + int(match[2])


def quantity(value: str, path: str) -> int:
    if value == "Out of stock":
        return 0
    match = re.fullmatch(r"In stock\s*\(([0-9]{1,6}) available\)", value)
    if not match:
        raise OutputValidationError(path, "Expected an exact available quantity.")
    return int(match[1])


def normalize(raw, link, source, rating, path):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", raw["upc"]):
        raise OutputValidationError(f"{path}.upc", "Expected a public product identifier.")
    return {
        **raw,
        "price_incl_tax": pennies(raw["price_incl_tax"], f"{path}.price_incl_tax"),
        "price_excl_tax": pennies(raw["price_excl_tax"], f"{path}.price_excl_tax"),
        "stock": quantity(raw["stock"], f"{path}.stock"),
        "rating": rating,
        "product_url": link,
        "url_source": source,
    }


def metrics(rows):
    count = len(rows)
    amount = sum(r["price_incl_tax"] for r in rows)
    value = sum(r["price_incl_tax"] * r["stock"] for r in rows)
    average = (
        (Decimal(amount) / count).quantize(Decimal(1), rounding=ROUND_HALF_UP) if count else None
    )
    # Large catalogs can exceed the decimal precision of a JSON number.
    if Decimal(str(value / 100)) * 100 != value:
        raise OutputValidationError(
            "outputs.total.inventory_value", "Value exceeds penny precision."
        )
    return {
        "count": count,
        "total_stock": sum(r["stock"] for r in rows),
        "average_price": float(average / 100) if count else None,
        "inventory_value": value / 100,
    }


def _display(row):
    return {
        **row,
        "price_incl_tax": row["price_incl_tax"] / 100,
        "price_excl_tax": row["price_excl_tax"] / 100,
    }


class Inventory:
    """Preserve the first verified record globally and count each UPC once per group."""

    def __init__(self, names):
        self.products = {}
        self.groups = {name: {} for name in names}

    def add(self, category, row, path):
        key = row["upc"]
        prior = self.products.get(key)
        if row["category"] != category and (not prior or prior["category"] != row["category"]):
            raise OutputValidationError(
                f"{path}.category", "The breadcrumb disagrees with the listing."
            )
        if prior:
            for field in (
                "title",
                "price_incl_tax",
                "price_excl_tax",
                "rating",
                "stock",
                "description",
            ):
                if row[field] != prior[field]:
                    raise OutputValidationError(
                        f"{path}.{field}", "Conflicting values for one UPC."
                    )
        else:
            self.products[key] = row
        self.groups[category][key] = row

    def report(self, inputs):
        rows = list(self.products.values())
        maximum = int(Decimal(str(inputs["max_price"])) * 100)
        matches = [
            row
            for row in rows
            if row["price_incl_tax"] <= maximum
            and row["rating"] >= inputs["min_rating"]
            and row["stock"] >= inputs["min_stock"]
        ]
        matches.sort(key=lambda row: (row["price_incl_tax"], -row["rating"], row["upc"]))
        return {
            "result": [_display(r) for r in rows],
            "filtered": [_display(r) for r in matches],
            "summary": [
                {"category": k, **metrics(list(v.values()))} for k, v in self.groups.items()
            ],
            "total": metrics(rows),
        }
