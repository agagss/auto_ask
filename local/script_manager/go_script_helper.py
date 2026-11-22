import re
from pathlib import Path

from .treesitter_script_helper import TreeSitterScriptHelper


class GoScriptHelper(TreeSitterScriptHelper):
    """
    Go via tree-sitter-go: functions, methods and type declarations
    (struct / interface / other). A `type ( ... )` group is split per type.

    Go methods are top-level declarations next to (not inside) their type,
    so a method's name carries its receiver type: `func (p *Parser) Parse()`
    is the unit "Parser.Parse" with tree title [method, Parser.Parse]. That
    keeps titles unique when several types have a method of the same name
    (String, Error, Len, ...), and find_symbols("Parse") still finds it.

    special_node("imports") is the whole import section (all import
    declarations), so [[imports]] can be replaced or appended to.
    """

    language = "go"
    extensions = (".go",)

    grammar_module = "tree_sitter_go"
    pip_name = "tree-sitter-go"

    wrapper_types = ("type_declaration",)

    PACKAGE_LINE_RE = re.compile(r"^package\s+\w+")
    IMPORT_BLOCK_RE = re.compile(r"^import\s*\(")
    IMPORT_LINE_RE = re.compile(r"^import\s+")
    DECL_LINE_RE = re.compile(r"^(?:func|type|var|const)\b")

    @staticmethod
    def _first_type_identifier(node, src: bytes) -> str:
        """
        Inputs: node (Node) - e.g. a method receiver parameter list;
        src (bytes).
        Output: str - text of the first type_identifier in it ("Parser" for
        "(p *Parser[T])"), "" if none.
        """
        stack = [node]
        while stack:
            cur = stack.pop()
            if cur.type == "type_identifier":
                return src[cur.start_byte:cur.end_byte].decode("utf-8", "replace")
            stack.extend(reversed(cur.children))
        return ""

    def _extent_node(self, node):
        """
        Inputs: node (Node).
        Output: Node - for a type_spec that is the only spec of its
        `type` declaration, the whole declaration (so the `type` keyword
        is included); otherwise the node itself.
        """
        parent = node.parent
        if (
            parent is not None
            and parent.type == "type_declaration"
            and node.type in ("type_spec", "type_alias")
        ):
            specs = [
                c for c in parent.children
                if c.type in ("type_spec", "type_alias")
            ]
            if len(specs) == 1:
                return parent
        return node

    def _describe(self, node, src):
        """
        Inputs: node (Node); src (bytes).
        Output: ("function", name), ("method", "Receiver.name") or
        (kind, name) for type specs, else None.
        """
        t = node.type

        if t == "function_declaration":
            name = self._field_text(node, "name", src)
            return ("function", name) if name else None

        if t == "method_declaration":
            name = self._field_text(node, "name", src)
            if not name:
                return None

            recv = node.child_by_field_name("receiver")
            receiver = self._first_type_identifier(recv, src) if recv else ""
            return ("method", f"{receiver}.{name}" if receiver else name)

        if t in ("type_spec", "type_alias"):
            name = self._field_text(node, "name", src)
            if not name:
                return None

            typ = node.child_by_field_name("type")
            kind = {
                "struct_type": "struct",
                "interface_type": "interface",
            }.get(typ.type if typ is not None else "", "type")
            return (kind, name)

        return None

    def special_node(self, name, script):
        """
        Inputs: name (str) - "imports"; script (str).
        Output: dict|None - for "imports": start/end = first and last line of
        the import section (every `import "x"` / `import ( ... )` before the
        first func/type/var/const). Without imports: start = the line after
        `package ...`, end = the package line, so a "modified" edit inserts
        there and an "added" edit goes right after the package line. None for
        other names.
        """
        if name != "imports":
            return None

        lines = script.splitlines()
        package_line = 0
        first = last = 0
        in_block = False

        for i, line in enumerate(lines, 1):
            if in_block:
                if line.strip().startswith(")"):
                    in_block = False
                    last = i
                continue
            if not package_line and self.PACKAGE_LINE_RE.match(line):
                package_line = i
            elif self.IMPORT_BLOCK_RE.match(line):
                first = first or i
                after_paren = line.split("(", 1)[1]
                if ")" in after_paren.split("//", 1)[0]:
                    last = i                       # import ("fmt") on one line
                else:
                    in_block = True
            elif self.IMPORT_LINE_RE.match(line):
                first = first or i
                last = i
            elif self.DECL_LINE_RE.match(line):
                break

        if first:
            return {"start": first, "end": last or first, "level": 0, "special": "imports"}
        return {"start": package_line + 1, "end": package_line, "level": 0,
                "special": "imports"}


class GoTracebackHandler:
    """
    Turns the stderr of a crashed Go program (a panic or a runtime fatal
    error) into a short report:

        RuntimeError: panic: runtime error: integer divide by zero

        Traceback (most recent call first):
          mathx/div.go:5 in app/mathx.Div(...)
          main.go:9 in main.main()
          (2 Go runtime frames hidden)

    Only the first goroutine (the one that crashed) is read. Frames outside
    project_root (the Go runtime, the standard library, module cache) are
    hidden unless no project frame exists.
    """

    REASON_RE = re.compile(r"^(?:panic: |fatal error: )")
    GOROUTINE_RE = re.compile(r"^goroutine \d+ \[")
    FILE_RE = re.compile(r"^\t(?P<file>.+?\.go):(?P<line>\d+)(?:\s+\+0x[0-9a-fA-F]+)?\s*$")

    def __init__(self, project_root, max_frames: int = 12):
        """
        Inputs: project_root (str|Path) - files under it are project frames;
        max_frames (int) - most frames listed.
        Output: None.
        """
        self.project_root = Path(project_root).resolve()
        self.max_frames = max_frames

    def _project_rel(self, file: str) -> str | None:
        """
        Inputs: file (str) - absolute path from a stack frame.
        Output: str|None - posix path relative to project_root, or None when
        the file is outside it.
        """
        try:
            return Path(file).resolve().relative_to(self.project_root).as_posix()
        except (ValueError, OSError):
            return None

    def format(self, stderr: str) -> str | None:
        """
        Inputs: stderr (str) - what the program wrote to stderr.
        Output: str|None - the report, or None when stderr holds no
        "panic:" / "fatal error:" line (the caller then shows stderr as is).
        """
        lines = stderr.splitlines()
        start = next((i for i, l in enumerate(lines) if self.REASON_RE.match(l)), None)
        if start is None:
            return None

        reason = []
        i = start
        while i < len(lines) and lines[i].strip() and not self.GOROUTINE_RE.match(lines[i]):
            reason.append(lines[i].strip())
            i += 1

        while i < len(lines) and not self.GOROUTINE_RE.match(lines[i]):
            i += 1
        i += 1                                     # skip "goroutine 1 [running]:"

        frames = []                                # (func, file, line, rel)
        while i + 1 < len(lines) and lines[i].strip():
            m = self.FILE_RE.match(lines[i + 1])
            if m:
                file = m.group("file")
                frames.append((lines[i].strip(), file, m.group("line"),
                               self._project_rel(file)))
                i += 2
            else:
                i += 1

        shown = [f for f in frames if f[3] is not None] or frames
        hidden = len(frames) - len(shown)
        out = ["RuntimeError: " + "\n".join(reason)]
        if frames:
            out += ["", "Traceback (most recent call first):"]
            for func, file, line, rel in shown[:self.max_frames]:
                out.append(f"  {rel or file}:{line} in {func}")
            if len(shown) > self.max_frames:
                out.append(f"  ... {len(shown) - self.max_frames} more frames")
            if hidden:
                out.append(f"  ({hidden} Go runtime/library frames hidden)")
        return "\n".join(out)
