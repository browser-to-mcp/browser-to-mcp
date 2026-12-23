"""The reporting contract uses integer pennies and exact availability."""

import csv
import json
import subprocess
import sys

import pytest

from browser_to_mcp.inventory.values import Inventory, normalize, pennies, quantity
from browser_to_mcp.structured_outputs import OutputValidationError


@pytest.mark.parametrize(
    "value", ["£1.0", "£1.234", "NaN", "1.00", "€2.00", "£-1.00", "£1.00/£2.00"]
)
def test_invalid_amounts_are_never_guessed(value):
    with pytest.raises(OutputValidationError) as failed:
        pennies(value, "item.price")
    assert failed.value.path == "item.price"
    assert value not in failed.value.message


@pytest.mark.parametrize("value", ["In stock", "Unknown", "2", "In stock (4 or 5 available)", ""])
def test_unknown_stock_is_not_zero(value):
    with pytest.raises(OutputValidationError):
        quantity(value, "item.stock")


def product():
    return normalize(
        dict(
            upc="0002",
            category="History",
            title='A, "B"',
            description="Résumé\nPart II",
            price_incl_tax="£28.08",
            price_excl_tax="£23.40",
            stock="In stock (14 available)",
        ),
        "https://example.org/products/2",
        "canonical",
        4,
        "row",
    )


def test_shared_upc_counted_once_per_group_and_overall():
    inventory = Inventory(["History", "Travel"])
    row = product()
    for name in ("History", "History", "Travel"):
        inventory.add(name, row, "row")
    result = inventory.report(dict(max_price=28.08, min_rating=4, min_stock=14))
    assert result["filtered"] == result["result"]
    assert result["total"] == dict(
        count=1, average_price=28.08, total_stock=14, inventory_value=393.12
    )
    assert [item["count"] for item in result["summary"]] == [1, 1]
    with pytest.raises(OutputValidationError, match="Conflicting"):
        inventory.add("Travel", {**row, "stock": 0}, "other")


def test_reporting_preserves_unicode_quotes_newlines_and_upcs(tmp_path):
    inventory = Inventory(["History"])
    inventory.add("History", product(), "row")
    result = inventory.report(dict(max_price=28.07, min_rating=4, min_stock=14))
    result["collection"] = dict(complete=True, unique_upcs=1)
    source = tmp_path / "response.json"
    source.write_text(json.dumps({"outputs": result}))
    path = tmp_path / "export"
    subprocess.run(
        [sys.executable, "-m", "examples.inventory_report", str(source), str(path)], check=True
    )
    with (path / "books_all.csv").open(encoding="utf-8", newline="") as f:
        (row,) = csv.DictReader(f)
    assert row["description"] == "Résumé\nPart II" and row["title"] == 'A, "B"'
    assert row["upc"] == "0002" and row["price_excl_tax"] == "23.40"
    with (path / "books_filtered.csv").open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        assert "upc" in reader.fieldnames and not list(reader)
