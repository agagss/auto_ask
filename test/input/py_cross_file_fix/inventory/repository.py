"""Loads items from a CSV file and looks them up by SKU."""
import csv
from pathlib import Path

from .models import Item


class Repository:
    """Holds the items of one CSV file, by SKU."""

    def __init__(self, path: str | Path):
        """Inputs: path (str|Path) - CSV with columns sku,name,price,qty. Output: None."""
        self._items: dict[str, Item] = {}
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                item = Item(row["sku"], row["name"], self._to_cents(row["price"]),
                            int(row["qty"]))
                self._items[item.sku] = item

    @staticmethod
    def _to_cents(price: str) -> int:
        """Inputs: price (str) - dollars, e.g. "3.50". Output: int - cents (350)."""
        return int(float(price))

    def find(self, sku: str) -> Item | None:
        """Inputs: sku (str). Output: Item | None - the item, or None if unknown."""
        return self._items.get(sku)

    def all(self) -> list[Item]:
        """Inputs: none. Output: list[Item] - every item, in file order."""
        return list(self._items.values())
