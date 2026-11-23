"""Data types of the inventory."""
from dataclasses import dataclass

from .services import format_price


@dataclass(frozen=True)
class Item:
    """One stock line. price_cents is the unit price in cents."""
    sku: str
    name: str
    price_cents: int
    qty: int

    def label(self) -> str:
        """Inputs: none. Output: str - e.g. "A1 Widget ($3.50 x 10)"."""
        return f"{self.sku} {self.name} ({format_price(self.price_cents)} x {self.qty})"
