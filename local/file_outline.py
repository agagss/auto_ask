"""
file_outline.py - the hierarchy (structure tree) of a requested file, and the
parts of it the LLM names, for "### extra file needed" answers.

    ### extra file needed: notes/setup.md                       -> hierarchy first (long files)
    ### extra file needed: notes/setup.md: [hierarchy]          -> only the hierarchy
    ### extra file needed: notes/setup.md: [h2, Install][h3, Linux]   -> just that part
    ### extra file needed: notes/setup.md: [all]                -> the whole file

Every outline is line based: each node has "title", "start" and "end" (1-based,
inclusive line numbers) and "children". Supported:
  - code files: the language helper of local.script_manager (titles such as
    "[class, Parser]", "[function, run]");
  - LaTeX (.tex): local.document_manager.latex_helper.LatexHelper (titles such as
    "[section, Results]", "proof");
  - Markdown (.md, .markdown): headings, titled "[h1, Title]" ... "[h6, Title]"
    (headings inside ``` fences are not headings).
Other files (.txt, data files, a helper or package that is missing) have no
outline: build() returns None and the caller sends the whole file.
"""
import re
from pathlib import Path

HIERARCHY = "hierarchy"                 # the request word for "only the hierarchy"
# The start section [[start]] of every outline: everything before the first
# declaration / section / heading (imports, constants, a preamble), the same in every
# file type. A request asks for it with [[start]] (or [start]).
START = "start"
START_TITLE = "[[start]]"
TEX_EXTS = (".tex",)
MD_EXTS = (".md", ".markdown")
MD_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
MD_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")


def _norm(text: str) -> str:
    """
    Inputs: text (str) - a node title.
    Output: str - whitespace collapsed and casefolded (titles are compared so).
    """
    return " ".join(text.split()).casefold()


def _md_outline(text: str) -> dict:
    """
    Inputs: text (str) - Markdown source.
    Output: dict - root {"title": "document", "start": 1, "end": n, "children"}; one
    node per heading, nested by level; a heading's part ends just before the next
    heading of the same or a higher level (or at the end of the file).
    """
    lines = text.splitlines()
    root = {"title": "document", "level": 0, "start": 1, "end": len(lines), "children": []}
    stack = [root]
    fence = None
    for i, line in enumerate(lines, 1):
        m = MD_FENCE_RE.match(line)
        if m:
            mark = m.group(1)[0]
            fence = None if fence == mark else (fence or mark)
            continue
        if fence:
            continue
        h = MD_HEADING_RE.match(line)
        if not h:
            continue
        level = len(h.group(1))
        while len(stack) > 1 and stack[-1]["level"] >= level:
            stack.pop()["end"] = i - 1
        node = {"title": f"[h{level}, {h.group(2).strip()}]", "level": level,
                "start": i, "end": len(lines), "children": []}
        stack[-1]["children"].append(node)
        stack.append(node)
    return root


def _tex_outline(text: str) -> dict:
    """
    Inputs: text (str) - LaTeX source.
    Output: dict - LatexHelper's nested tree turned into line numbers (its nodes
    carry character offsets). Raises ImportError when pylatexenc is missing.
    """
    from local.document_manager.latex_helper import LatexHelper

    tree = LatexHelper(tex_source=text).build_cascade_structure(return_type="nested")

    def line_of(pos: int) -> int:
        """Inputs: pos (int) - char offset. Output: int - its 1-based line number."""
        return text.count("\n", 0, max(0, pos)) + 1

    def convert(node: dict) -> dict:
        """Inputs: node (dict) - LatexHelper node. Output: dict - line-based copy."""
        start, end = node.get("start"), node.get("end")
        out = {"title": node["title"],
               "start": line_of(start) if start is not None else 1,
               "end": line_of(end - 1) if end else len(text.splitlines()),
               "children": [convert(c) for c in node.get("children", [])]}
        return out

    root = convert(tree)
    root["start"], root["end"] = 1, len(text.splitlines())
    return root


def build(path: Path, text: str, script_helper=None) -> dict | None:
    """
    Inputs: path (Path) - the file (its extension picks the outliner); text (str) -
    its content; script_helper - the session's ScriptHelperRegistry (code files).
    Output: dict | None - the line-based outline root, or None when the file type
    has no outline, the needed helper / package is missing, or the outline is empty
    (no declaration, section or heading at all). Never raises.
    """
    ext = path.suffix.lower()
    try:
        if ext in MD_EXTS:
            root = _md_outline(text)
        elif ext in TEX_EXTS:
            root = _tex_outline(text)
        elif script_helper is not None:
            helper = script_helper.helper_for(path)
            root = helper.build_cascade_structure(text, return_type="nested")
        else:
            return None
    except Exception as e:                       # unknown type, missing grammar, bad source
        print(f"[Outline] No hierarchy for {path.name}: {e}")
        return None
    if not root.get("children"):
        return None
    _add_start_node(root, text)
    return root


def _add_start_node(root: dict, text: str) -> None:
    """
    Inputs: root (dict) - an outline with at least one child; text (str) - the file.
    Output: None. Puts the start section first among root's children: {"title":
    "[[start]]", "start": 1, "end": n, "special": "start"} - lines 1..n, everything
    before the first declaration / section / heading (blank lines right before it not
    counted). Nothing is added when that is empty or already there.
    """
    children = root.get("children", [])
    if any(c.get("special") == START for c in children):
        return
    firsts = [c["start"] for c in children if isinstance(c.get("start"), int) and c["start"] >= 1]
    if not firsts:
        return
    lines = text.splitlines()
    end = min(min(firsts) - 1, len(lines))
    while end > 0 and not lines[end - 1].strip():
        end -= 1
    if end < 1:
        return
    children.insert(0, {"title": START_TITLE, "start": 1, "end": end, "children": [],
                        "special": START})


def size(text_lines: list[str], node: dict) -> int:
    """
    Inputs: text_lines (list[str]) - the file's lines (keepends=True); node (dict).
    Output: int - characters in the node's lines.
    """
    return sum(len(x) for x in text_lines[node["start"] - 1:node["end"]])


def render(root: dict, text: str) -> str:
    """
    Inputs: root (dict) - from build(); text (str) - the file's content.
    Output: str - one line per node, indented by depth, with its line range and
    size, e.g. "|_ [h2, Install]  (lines 12-40, 1,830 chars)"; the titles are the
    ones to copy into a request.
    """
    lines = text.splitlines(keepends=True)
    out: list[str] = []

    def walk(node: dict, depth: int) -> None:
        """Inputs: node (dict), depth (int). Output: None; appends one line per child."""
        for child in node["children"]:
            out.append(f"{'  ' * depth}|_ {child['title']}  (lines {child['start']}-"
                       f"{child['end']}, {size(lines, child):,} chars)")
            walk(child, depth + 1)

    walk(root, 0)
    return "\n".join(out)


def find(root: dict, titles: list[str]) -> dict | None:
    """
    Inputs: root (dict) - from build(); titles (list[str]) - one request path,
    outermost first, e.g. ["[h2, Install]", "[h3, Linux]"].
    Output: dict | None - the node at that path (first match per level; whitespace
    and case ignored; a requested "[kind, name]" also matches a title that only
    continues it, e.g. a heading whose text holds a comma), or None.
    """
    current = root
    for title in titles:
        if current is root and title.strip("[] \t").casefold() == START:
            current = next((c for c in root["children"] if c.get("special") == START), None)
            if current is None:
                return None
            continue
        want = _norm(title)
        prefix = want[:-1] if want.endswith("]") else want
        children = current["children"]
        current = (next((c for c in children if _norm(c["title"]) == want), None)
                   or next((c for c in children if _norm(c["title"]).startswith(prefix)), None))
        if current is None:
            return None
    return current


def extract(text: str, node: dict) -> str:
    """
    Inputs: text (str) - the file's content; node (dict) - from find().
    Output: str - the node's lines, exactly as in the file.
    """
    return "".join(text.splitlines(keepends=True)[node["start"] - 1:node["end"]])
