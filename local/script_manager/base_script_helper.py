from dataclasses import dataclass
from pathlib import Path


@dataclass
class CodeUnit:
    """
    One declaration (function, class, method, ...) of a source file.

    name        - declared name ("<anonymous>" if none)
    kind        - "function", "class", "method", "struct", "impl", ...
    start_line  - 1-based first line (leading comments/attributes included)
    end_line    - 1-based last line
    text        - source text of the whole declaration, nested code included
    parent      - dotted name of the enclosing declaration ("" if none),
                  e.g. "Parser" for the method Parser.parse
    top_level   - True for level-1 declarations (what split() returns)
    """

    name: str
    kind: str
    start_line: int
    end_line: int
    text: str
    parent: str = ""
    top_level: bool = True

    @property
    def qualname(self) -> str:
        """
        Inputs: none.
        Output: str - "parent.name", or just name for level-1 declarations.
        """
        return f"{self.parent}.{self.name}" if self.parent else self.name


class BaseScriptHelper:
    """
    Common interface for every per-language script helper.

    Subclasses set `language` / `extensions` and implement definitions().
    Everything else (split_units, split, split_files, add_line_indexs) is
    shared.
    """

    language = "text"
    extensions: tuple = ()

    def definitions(self, script: str) -> list[CodeUnit]:
        """
        Inputs: script (str) - full source text.
        Output: list[CodeUnit] - EVERY function/class/method declaration at
        any nesting depth, in source order (top_level marks level-1 ones).
        """
        raise NotImplementedError

    def split_units(self, script: str) -> list[CodeUnit]:
        """
        Inputs: script (str) - full source text.
        Output: list[CodeUnit] - level-1 declarations only, each containing
        all of its nested code.
        """
        return [d for d in self.definitions(script) if d.top_level]

    def split(self, script: str) -> list[str]:
        """
        Inputs: script (str) - full source text.
        Output: list[str] - the text of each level-1 unit.
        """
        return [u.text for u in self.split_units(script)]

    def split_files(self, filenames: list[str]) -> dict[str, list[str]]:
        """
        Inputs: filenames (list[str]) - source files of this language.
        Output: dict[str, list[str]] - {filename: level-1 unit texts}.
        """
        return {
            f: self.split(Path(f).read_text(encoding="utf-8", errors="replace"))
            for f in filenames
        }

    @staticmethod
    def add_line_indexs(script: str) -> str:
        """
        Inputs: script (str) - source text.
        Output: str - the same text with "N: " (1-based) before every line.
        """
        lines = script.splitlines(keepends=True)

        return "".join(
            f"{index}: {line}"
            for index, line in enumerate(lines, start=1)
        )

    def build_cascade_structure(self, script: str, return_type: str = "tree"):
        """
        Inputs: script (str) - source text; return_type (str) - "tree" (indented
        string), "nested" (root dict with children) or "dict" (flat, by node id).
        Output: str | dict - the declaration hierarchy of the file; every node has
        id, type, name, title, level, start, end and children.
        """
        if return_type not in {"tree", "nested", "dict"}:
            raise ValueError("return_type must be 'tree', 'nested' or 'dict'")

        root = {"id": "root", "type": "root", "title": "module", "level": -1,
                "start": 1, "end": len(script.splitlines()), "children": []}
        stack = [root]
        for i, u in enumerate(self.definitions(script), start=1):
            while len(stack) > 1 and u.start_line > stack[-1]["end"]:
                stack.pop()
            node = {"id": f"node_{i}", "type": u.kind, "name": u.name,
                    "title": f"[{u.kind}, {u.name}]", "level": len(stack) - 1,
                    "start": u.start_line, "end": u.end_line, "children": []}
            stack[-1]["children"].append(node)
            stack.append(node)

        if return_type == "nested":
            return root
        if return_type == "dict":
            return self._tree_to_dict(root)
        return self._tree_to_string(root).rstrip()

    @staticmethod
    def find_node(tree: dict, path: list) -> dict | None:
        """
        Inputs: tree (dict) - nested tree from build_cascade_structure("nested");
        path (list[str]) - node titles, e.g. ["[class, A]", "[function, run]"].
        Output: dict|None - the node at that path (first match per level; whitespace
        and case ignored), or None if any level is missing. Code nodes carry 1-based
        inclusive line numbers in "start"/"end".
        """
        def norm(text: str) -> str:
            """Inputs: text (str). Output: str - whitespace-collapsed, casefolded."""
            return " ".join(text.split()).casefold()

        current = tree
        for title in path:
            current = next(
                (c for c in current["children"] if norm(c["title"]) == norm(title)),
                None,
            )
            if current is None:
                return None
        return current

    def special_node(self, name: str, script: str) -> dict | None:
        """
        Inputs: name (str) - lowercase pseudo node ("imports", "main"); script (str).
        Output: dict|None - {"start","end","level","special"} for code that is not a
        declaration; None if the language has no such node. Overridden per language.
        """
        return None
       
    @staticmethod
    def _tree_to_string(node: dict, prefix: str = "") -> str:
        """Inputs: node (dict), prefix (str). Output: str - '|_ title' lines, indented per level."""
        out = f"{prefix}|_ {node['title']}\n"
        for child in node["children"]:
            out += BaseScriptHelper._tree_to_string(child, prefix + "  ")
        return out

    @staticmethod
    def _tree_to_dict(root: dict) -> dict:
        """Inputs: root (dict). Output: dict - {id: node without children, plus parent_id and child ids}."""
        result = {}
        def walk(n, parent_id=None):
            item = {k: v for k, v in n.items() if k != "children"}
            item["parent_id"], item["children"] = parent_id, [c["id"] for c in n["children"]]
            result[n["id"]] = item
            for c in n["children"]:
                walk(c, n["id"])
        walk(root)
        return result
