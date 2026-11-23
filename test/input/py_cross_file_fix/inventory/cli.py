"""python -m inventory report <csv>   |   python -m inventory show <csv> <sku>"""
import sys

from .models import format_price
from .services import InventoryService


def main(argv: list[str]) -> int:
    """Inputs: argv (list[str]). Output: int - exit code."""
    if len(argv) == 2 and argv[0] == "report":
        svc = InventoryService(argv[1])
        print(f"total value: {format_price(svc.total_value_cents())}")
        print("low stock:   " + (", ".join(svc.low_stock()) or "none"))
        return 0
    if len(argv) == 3 and argv[0] == "show":
        print(InventoryService(argv[1]).item(argv[2]).label())
        return 0
    print(__doc__)
    return 2
