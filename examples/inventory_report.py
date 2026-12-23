"""Write a completed MCP inventory response into a new local report directory."""

import argparse
import csv
import json
from decimal import Decimal
from pathlib import Path

FIELDS = (
    "title",
    "category",
    "upc",
    "price_incl_tax",
    "price_excl_tax",
    "rating",
    "stock",
    "description",
    "product_url",
    "url_source",
)


def csv_row(row):
    return {
        key: format(Decimal(str(row[key])), ".2f")
        if key in {"price_incl_tax", "price_excl_tax"}
        else str(row[key])
        for key in FIELDS
    }


def export(outputs: dict, directory: Path) -> None:
    """Write the tool's computed rows and metrics without changing membership or order."""
    status = outputs["collection"]
    if status["complete"] is not True or status["unique_upcs"] != len(outputs["result"]):
        raise ValueError("A complete inventory is required.")
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, key in (("books_all", "result"), ("books_filtered", "filtered")):
        path = directory / f"{name}.csv"
        rows = [csv_row(row) for row in outputs[key]]
        with path.open("x", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        with path.open(encoding="utf-8", newline="") as stream:
            reader = csv.DictReader(stream)
            if reader.fieldnames != list(FIELDS) or list(reader) != rows:
                raise ValueError(f"Could not verify {name}.csv")
    metrics = {key: outputs[key] for key in ("summary", "total", "collection")}
    path = directory / "category_summary.json"
    path.write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    if json.loads(path.read_text(encoding="utf-8")) != metrics:
        raise ValueError("Could not verify category_summary.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("response", type=Path, help="Saved MCP structuredContent JSON")
    parser.add_argument("directory", type=Path, help="New output directory")
    args = parser.parse_args()
    export(json.loads(args.response.read_text(encoding="utf-8"))["outputs"], args.directory)
