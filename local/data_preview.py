"""
data_preview.py - what the LLM gets for a data file it asks for (pure Python, no
DuckDB): the head of a text table (.csv / .tsv) and the summary / content of a
JSON file (.json, and .jsonl / .ndjson: one JSON value per line).

  ### I need: file summary: data/x.json   -> json_summary(): the merged key tree
  ### I need: file content: data/x.json   -> json_content(): the whole file when it
                                             holds at most MAX_JSON_ITEMS values,
                                             else one example per key chain
  ### I need: file content: data/x.csv    -> csv_head(): every record when there are
                                             at most MAX_ROW_DISPLAY, else the first
                                             MAX_ROW_DISPLAY (with the header line)

Binary tables (.xlsx, .parquet, databases) are read by local/table_helper.py.

The merged key tree: arrays are transparent - the elements of an array are merged
into the node of the key that holds it, and every key counts how often it occurs.
E.g. {"aaa": [50 x {"bbb": {"ccc": 1}}, 50 x {"bbb": {"ddd": 2}}]} gives

    |_ 'aaa'  list (100 items)
      |_ 100x 'bbb'
        |_ 50x 'ccc'  int
        |_ 50x 'ddd'  int
"""
import csv
import io
import json
from collections import Counter
from pathlib import Path

MAX_ROW_DISPLAY = 50        # rows of a table sent for "file content" (all when fewer)
MAX_JSON_ITEMS = 500        # JSON values sent whole for "file content" (else sampled)
MAX_SUMMARY_LINES = 400     # lines of a merged key tree (deeper / wider ones are cut)

JSON_EXTS = (".json",)
JSON_LINES_EXTS = (".jsonl", ".ndjson")
DATA_JSON_EXTS = JSON_EXTS + JSON_LINES_EXTS
TEXT_TABLE_EXTS = (".csv", ".tsv")


def is_json_data(path: str | Path) -> bool:
    """Inputs: path (str|Path). Output: bool - a .json / .jsonl / .ndjson file."""
    return Path(path).suffix.lower() in DATA_JSON_EXTS


# ---------------------------------------------------------------------------
# Text tables
# ---------------------------------------------------------------------------

def csv_head(text: str, path: str | Path = "", max_rows: int = MAX_ROW_DISPLAY):
    """
    Inputs: text (str) - a .csv / .tsv file's content; path (str|Path) - its name
    (a .tsv is read tab-separated); max_rows (int) - most data records kept.
    Output: (head, rows, cut) - head (str) is the file's first lines exactly as
    written: the header line and the first max_rows records (a quoted field spanning
    lines stays whole); rows (int) - data records in the whole file (the header not
    counted); cut (bool) - records were left out.
    """
    delimiter = "\t" if Path(path).suffix.lower() == ".tsv" else ","
    lines = text.splitlines(keepends=True)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows, keep_lines = -1, len(lines)           # -1: the header is not a data row
    for _ in reader:
        rows += 1
        if rows == max_rows:
            keep_lines = reader.line_num        # lines read up to this record
    rows = max(rows, 0)
    cut = rows > max_rows
    return ("".join(lines[:keep_lines]) if cut else text), rows, cut


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------

def load_json(text: str, path: str | Path = ""):
    """
    Inputs: text (str) - the file's content; path (str|Path) - its name.
    Output: the parsed value; a .jsonl / .ndjson file is a list of its non-empty
    lines' values. Raises ValueError when it is not valid JSON.
    """
    if Path(path).suffix.lower() in JSON_LINES_EXTS:
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    return json.loads(text)


def count_items(value) -> int:
    """
    Inputs: value - a parsed JSON value.
    Output: int - every value in it: each object, array, string, number, bool and
    null counts once (the root included).
    """
    total, stack = 0, [value]
    while stack:
        v = stack.pop()
        total += 1
        if isinstance(v, dict):
            stack.extend(v.values())
        elif isinstance(v, list):
            stack.extend(v)
    return total


def _type_name(v) -> str:
    """Inputs: v - a JSON scalar. Output: str - its JSON type (str, int, float, bool, null)."""
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    return {int: "int", float: "float", str: "str"}.get(type(v), type(v).__name__)


class _Node:
    """One key chain of the merged key tree: how often it occurs, its value types,
    how many array items it held, its child keys (in first-seen order)."""

    __slots__ = ("count", "types", "list_items", "children")

    def __init__(self):
        """Inputs: none. Output: None."""
        self.count = 0
        self.types: Counter = Counter()
        self.list_items = 0
        self.children: dict[str, "_Node"] = {}


def _merge(value, node: _Node) -> None:
    """
    Inputs: value - a JSON value; node (_Node) - the key chain it belongs to.
    Output: None. Adds value into node: an object's keys become children (each
    occurrence counted), an array's items are merged into node itself (arrays are
    transparent), a scalar adds its type.
    """
    stack = [(value, node)]
    while stack:
        v, n = stack.pop()
        if isinstance(v, dict):
            n.types["object"] += 1
            for k, child_value in v.items():
                child = n.children.get(k)
                if child is None:
                    child = n.children[k] = _Node()
                child.count += 1
                stack.append((child_value, child))
        elif isinstance(v, list):
            n.types["list"] += 1
            n.list_items += len(v)
            stack.extend((item, n) for item in reversed(v))
        else:
            n.types[_type_name(v)] += 1


def _node_note(n: _Node) -> str:
    """Inputs: n (_Node). Output: str - its value types, e.g. "int", "str|null",
    "list (100 items)"; objects are not named (their keys are shown below)."""
    parts = []
    if n.types.get("list"):
        parts.append(f"list ({n.list_items:,} items)")
    scalars = [t for t in n.types if t not in ("object", "list")]
    if scalars:
        parts.append("|".join(scalars))
    return "  " + ", ".join(parts) if parts else ""


def json_summary(value, max_lines: int = MAX_SUMMARY_LINES) -> str:
    """
    Inputs: value - a parsed JSON value; max_lines (int) - most lines.
    Output: str - the merged key tree ('|_ ' lines indented by depth): every key
    chain once, with "Nx" when it occurs more than once and its value types; arrays
    are transparent (their items are merged). The root's own kind comes first.
    """
    root = _Node()
    root.count = 1
    _merge(value, root)
    lines = [f"[root]{_node_note(root) or '  object'}"]

    def walk(n: _Node, depth: int) -> None:
        """Inputs: n (_Node); depth (int). Output: None; adds n's children's lines."""
        for key, child in n.children.items():
            if len(lines) >= max_lines:
                return
            times = f"{child.count:,}x " if child.count > 1 else ""
            lines.append(f"{'  ' * depth}|_ {times}{json.dumps(key, ensure_ascii=False)}"
                         f"{_node_note(child)}")
            walk(child, depth + 1)

    walk(root, 0)
    if len(lines) >= max_lines:
        lines.append(f"... (cut at {max_lines} lines)")
    return "\n".join(lines)


_NOTHING = object()


def _sample(value, path: tuple, seen: set):
    """
    Inputs: value - a JSON value; path (tuple) - its key chain (array items share
    their array's chain); seen (set) - key chains already kept.
    Output: (pruned, added) - the value with only what shows a key chain not seen
    before (each object keeps its keys that are new or lead to something new; an
    array keeps its first item and every item that adds a new chain), and whether it
    added any new chain.
    """
    if isinstance(value, dict):
        out, added = {}, False
        for k, v in value.items():
            kp = path + (k,)
            new = kp not in seen
            seen.add(kp)
            sub, sub_added = _sample(v, kp, seen)
            if new or sub_added:
                out[k] = sub
                added = True
        return out, added
    if isinstance(value, list):
        out, added = [], False
        for i, item in enumerate(value):
            sub, sub_added = _sample(item, path, seen)
            if sub_added or i == 0:
                out.append(sub)
                added = added or sub_added
        return out, added
    return value, False


def json_content(text: str, path: str | Path = "", max_items: int = MAX_JSON_ITEMS):
    """
    Inputs: text (str) - a JSON / JSON Lines file's content; path (str|Path) - its
    name; max_items (int) - most values sent whole.
    Output: (content, items, whole) - the text to send, the values the file holds
    (count_items) and whether content is the whole file. At most max_items values:
    the file as it is. More: one example per key chain (_sample) - every key chain of
    the file appears once - as indented JSON (JSON Lines: one kept line per line).
    Raises ValueError when the file is not valid JSON.
    """
    value = load_json(text, path)
    items = count_items(value)
    if items <= max_items:
        return text, items, True
    pruned, _ = _sample(value, (), set())
    if Path(path).suffix.lower() in JSON_LINES_EXTS:
        body = "\n".join(json.dumps(v, ensure_ascii=False) for v in pruned)
    else:
        body = json.dumps(pruned, indent=2, ensure_ascii=False)
    return body, items, False
