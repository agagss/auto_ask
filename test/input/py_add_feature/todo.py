"""A tiny to-do list on the command line.

    python todo.py add "buy milk"
    python todo.py list
"""
import sys


class TodoList:
    """Holds to-do items in memory."""

    def __init__(self):
        """Inputs: none. Output: None; starts with no items."""
        self.items = []

    def add(self, text):
        """Inputs: text (str). Output: int - the new item's number (1-based)."""
        self.items.append(text)
        return len(self.items)

    def lines(self):
        """Inputs: none. Output: list[str] - "N. text" for every item."""
        return [f"{i}. {t}" for i, t in enumerate(self.items, 1)]


def main(argv):
    """Inputs: argv (list[str]). Output: int - exit code."""
    todo = TodoList()
    if argv[:1] == ["add"] and len(argv) == 2:
        print(f"added #{todo.add(argv[1])}")
    elif argv[:1] == ["list"]:
        print("\n".join(todo.lines()) or "(empty)")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
