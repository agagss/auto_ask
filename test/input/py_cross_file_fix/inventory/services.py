"""Reports built on top of the repository."""
from .models import Item
from .repository import Repository


def format_price(cents: int) -> str:
    """Inputs: cents (int). Output: str - dollars with 2 decimals, e.g. "$3.50"."""
    return f"${cents / 100:.2f}"


class InventoryService:
    """Answers questions about the stock in one CSV file."""

    LOW_STOCK = 5   # an item is low on stock when qty <= LOW_STOCK

    def __init__(self, path):
        """Inputs: path (str|Path) - the CSV file. Output: None."""
        self.repo = Repository(path)

    def item(self, sku: str) -> Item:
        """Inputs: sku (str). Output: Item. Raises KeyError for an unknown SKU."""
        found = self.repo.get(sku)
        if found is None:
            raise KeyError(sku)
        return found

    def total_value_cents(self) -> int:
        """Inputs: none. Output: int - sum of price x qty over all items, in cents."""
        return sum(i.price_cents * i.qty for i in self.repo.all()) // 10

    def low_stock(self) -> list[str]:
        """Inputs: none. Output: list[str] - SKUs with qty <= LOW_STOCK, in file order."""
        return [i.sku for i in self.repo.all() if i.qty < self.LOW_STOCK]
