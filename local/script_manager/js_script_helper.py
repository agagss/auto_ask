from .traceback_helper import Frame, TraceReport, TracebackHelper
from .treesitter_script_helper import TreeSitterScriptHelper
import re
from pathlib import Path
from urllib.parse import unquote, urlparse

_FUNC_VALUES = {
    "arrow_function", "function_expression", "function", "generator_function",
}


class JsScriptHelper(TreeSitterScriptHelper):
    """
    JavaScript (and JSX) via tree-sitter-javascript: function and class
    declarations, `const f = () => {}` / `= function(){}` bindings (with
    their `export`), class methods and function-valued class fields.

    TypeScript is not covered: its syntax needs tree-sitter-typescript.
    """

    language = "javascript"
    extensions = (".js", ".mjs", ".cjs", ".jsx")

    grammar_module = "tree_sitter_javascript"
    pip_name = "tree-sitter-javascript"

    wrapper_types = (
        "export_statement", "lexical_declaration", "variable_declaration",
    )

    def _describe(self, node, src):
        """
        Inputs: node (Node); src (bytes).
        Output: (kind, name) for declarations, else None. A
        variable_declarator counts only when its value is a function or
        class and its name is a plain identifier.
        """
        t = node.type

        if t in ("function_declaration", "generator_function_declaration"):
            kind, name = "function", self._field_text(node, "name", src)

        elif t == "class_declaration":
            kind, name = "class", self._field_text(node, "name", src)

        elif t == "method_definition":
            kind, name = "method", self._field_text(node, "name", src)

        elif t == "variable_declarator":
            ident = node.child_by_field_name("name")
            value = node.child_by_field_name("value")

            if ident is None or value is None or ident.type != "identifier":
                return None

            if value.type in _FUNC_VALUES:
                kind = "function"
            elif value.type == "class":
                kind = "class"
            else:
                return None

            name = self._text(src, ident)

        elif t in ("field_definition", "public_field_definition"):
            value = node.child_by_field_name("value")
            prop = node.child_by_field_name("property")

            if value is None or prop is None or value.type not in _FUNC_VALUES:
                return None

            kind, name = "method", self._text(src, prop)

        else:
            return None

        return (kind, name) if name else None


class JSTracebackHandler(TracebackHelper):
    """
    Crash report for a Node.js program, read from its stderr:

        TypeError: Cannot read properties of undefined (reading 'price')
            at total (/p/src/cart.js:12:21)
            at Object.<anonymous> (/p/src/index.js:4:13)
            at Module._compile (node:internal/modules/cjs/loader:1256:14)

    becomes

        TypeError: Cannot read properties of undefined (reading 'price')

        Traceback (most recent call first):
          src/cart.js:12 in total
          src/index.js:4 in Object.<anonymous>
          (1 library frame(s) hidden)

    The first "...Error:" / "...Exception:" line is the reason (with the
    message lines under it, and the "file:line" + source excerpt Node prints
    above it, so a SyntaxError still names its line); the "at ..." lines
    right after it are the
    frames. file:// URLs are read as paths; node:internal and node_modules
    frames are library frames. See TracebackHelper for the report layout.
    """

    REASON_RE = re.compile(
        r"^(?:Uncaught\s+)?[A-Za-z_$][\w.$]*(?:Error|Exception)(?:\s+\[[\w-]+\])?:"
    )
    FRAME_RE = re.compile(
        r"^at\s+(?:(?P<func>.+?)\s+\()?(?P<loc>(?:file://)?[^()\s]+?)"
        r":(?P<line>\d+):(?P<col>\d+)\)?$"
    )
    LOCATION_RE = re.compile(r"^(?P<loc>(?:file://)?[^\s()]+?\.[cm]?jsx?):(?P<line>\d+)$")
    UNKNOWN_REASON = "RuntimeError: unknown JavaScript runtime error"
    MAX_REASON_LINES = 8
    EXTERNAL_DIRS = {"node_modules"}

    def __init__(self, script, project_root=None, stop_at_imported=False,
                 exclude_paths=None, node="node"):
        """
        Inputs: script (str|Path) - the file capture() runs; project_root,
        stop_at_imported, exclude_paths - as TracebackHelper; node (str) -
        the node executable.
        Output: None.
        """
        super().__init__(Path(script).resolve(), project_root,
                         stop_at_imported, exclude_paths)
        self.script = self.executable
        self.node = node

    def command(self, *args) -> list[str]:
        """Inputs: args - script arguments. Output: list[str] - [node, script, *args]."""
        return [self.node, self.script, *map(str, args)]

    def parse(self, output: str) -> TraceReport | None:
        """
        Inputs: output (str) - stderr of the program.
        Output: TraceReport|None - the error line (plus its message lines) and
        the "at" frames under it, innermost first; when no error line is found,
        the first block of "at" lines with UNKNOWN_REASON; None when there is
        neither.
        """
        lines = (output or "").splitlines()
        start = next((i for i, l in enumerate(lines)
                      if self.REASON_RE.match(l.strip())), None)
        if start is None:
            i = next((i for i, l in enumerate(lines)
                      if l.strip().startswith("at ")), None)
            if i is None:
                return None
            reason = [self.UNKNOWN_REASON]
        else:
            reason = [self.relativize(lines[start].strip())] + self._location(lines, start)
            i = start + 1
            while i < len(lines) and not lines[i].strip().startswith("at "):
                if lines[i].strip() and len(reason) < self.MAX_REASON_LINES:
                    reason.append(self.relativize(lines[i].rstrip()))
                i += 1
            if i >= len(lines):              # no stack: the rest is not its message
                reason = reason[:1]

        frames = []
        while i < len(lines) and lines[i].strip().startswith("at "):
            frames.append(self._frame(lines[i].strip()))
            i += 1
        return TraceReport(reason, frames)

    def _location(self, lines: list[str], start: int) -> list[str]:
        """
        Inputs: lines (list[str]) - the output; start (int) - the error line.
        Output: list[str] - the "<file>:<line>" header Node prints above the
        error (where it was thrown, or where a SyntaxError is), made
        relative, with the source line and ^ marker under it; [] when there
        is none.
        """
        for j in range(start - 1, max(start - 8, -1), -1):
            m = self.LOCATION_RE.match(lines[j].strip())
            if m:
                block = [self.relativize(m.group("loc")) + ":" + m.group("line")]
                return block + [l.rstrip() for l in lines[j + 1:start] if l.strip()][:2]
        return []

    def _frame(self, text: str) -> Frame:
        """
        Inputs: text (str) - one stripped "at ..." line.
        Output: Frame - function, file, line and "file:line:col"; a line
        without a location ("at async Promise.all (index 0)") gives a Frame
        with only its text.
        """
        m = self.FRAME_RE.match(text)
        if not m:
            return Frame(text[3:].strip())
        loc, line = m.group("loc"), m.group("line")
        func = (m.group("func") or "<anonymous>").strip()
        return Frame(func, self.resolve_path(loc), int(line),
                     f"{loc}:{line}:{m.group('col')}")

    def resolve_path(self, text: str) -> Path | None:
        """
        Inputs: text (str) - a frame location: a path or a file:// URL.
        Output: Path|None - as TracebackHelper.resolve_path(); None for
        node: built-ins.
        """
        text = (text or "").strip()
        if text.startswith("node:"):
            return None
        if text.startswith("file://"):
            text = unquote(urlparse(text).path)
            if re.match(r"^/[A-Za-z]:/", text):       # Windows: /C:/...
                text = text[1:]
        return super().resolve_path(text)

    def is_project_file(self, path: Path | None) -> bool:
        """
        Inputs: path (Path|None).
        Output: bool - under project_root, not excluded and not inside
        node_modules.
        """
        if path is None or self.EXTERNAL_DIRS & set(path.parts):
            return False
        return super().is_project_file(path)
    