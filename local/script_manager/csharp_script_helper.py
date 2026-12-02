from .traceback_helper import Frame, TraceReport, TracebackHelper
from .treesitter_script_helper import TreeSitterScriptHelper
import re
from pathlib import Path

class CSharpScriptHelper(TreeSitterScriptHelper):
    """
    C# via tree-sitter-c-sharp: classes, structs, interfaces, enums and
    records are level-1 units (attributes and modifiers included); methods,
    constructors, destructors and local functions are reachable through
    definitions() with the enclosing type as parent.

    Namespaces (block and file-scoped) are transparent, so the types inside
    them are level-1 units and the namespace appears in CodeUnit.parent.
    """

    language = "csharp"
    extensions = (".cs",)

    grammar_module = "tree_sitter_c_sharp"
    pip_name = "tree-sitter-c-sharp"

    transparent_types = (
        "namespace_declaration",
        "file_scoped_namespace_declaration",
        "declaration_list",
        "global_statement",
    )

    _KINDS = {
        "class_declaration": "class",
        "struct_declaration": "struct",
        "interface_declaration": "interface",
        "enum_declaration": "enum",
        "record_declaration": "record",
        "record_struct_declaration": "record",
        "method_declaration": "method",
        "constructor_declaration": "constructor",
        "destructor_declaration": "destructor",
        "local_function_statement": "function",
    }

    def _container_name(self, node, src):
        """
        Inputs: node (Node); src (bytes).
        Output: str|None - the namespace name for namespace nodes, else
        None.
        """
        if node.type in (
            "namespace_declaration", "file_scoped_namespace_declaration"
        ):
            return self._field_text(node, "name", src) or None
        return None

    def _describe(self, node, src):
        """
        Inputs: node (Node); src (bytes).
        Output: (kind, name) for type/method/constructor declarations,
        else None.
        """
        kind = self._KINDS.get(node.type)
        if not kind:
            return None

        name = self._field_text(node, "name", src)
        return (kind, name) if name else None


    def special_node(self, name, script):
        """
        Inputs: name (str) - "imports"; script (str).
        Output: dict|None - start == end == last `using X;` line (0 if none).
        """
        if name != "imports":
            return None
        ends = [i for i, l in enumerate(script.splitlines(), 1)
                if re.match(r"\s*(global\s+)?using\s+[^(;]+;\s*$", l)]
        last = max(ends) if ends else 0
        return {"start": last, "end": last, "level": 0, "special": "imports"}


class CSharpTracebackHandler(TracebackHelper):
    """
    Crash report for a .NET program, read from its output:

        Unhandled exception. System.DivideByZeroException: Attempted to divide by zero.
           at Shop.Pricing.Unit(Int32 n) in /p/Pricing.cs:line 9
           at Shop.Program.Main() in /p/Program.cs:line 5

    becomes

        Unhandled exception. System.DivideByZeroException: Attempted to divide by zero.

        Traceback (most recent call first):
          Pricing.cs:9 in Shop.Pricing.Unit(Int32 n)
          Program.cs:5 in Shop.Program.Main()

    With an inner exception (" ---> ..."), .NET prints the inner stack
    first: it is the traceback, and the outer stack (after "--- End of inner
    exception stack trace ---") is an extra section. Frames without
    "in <file>:line N" (the framework, or a build without .pdb) are library
    frames. See TracebackHelper for the report layout.
    """

    REASON_RE = re.compile(r"\b[\w.]+(?:Exception|Error|Fault):")
    FRAME_RE = re.compile(r"^at\s+(?P<func>.+?)(?:\s+in\s+(?P<file>.+?):line\s+(?P<line>\d+))?$")
    INNER_END = "--- End of inner exception stack trace ---"
    UNKNOWN_REASON = "Error: unknown C# error"
    MAX_REASON_LINES = 5

    def __init__(self, executable, project_root=None, stop_at_imported=False,
                 exclude_paths=None, dotnet="dotnet"):
        """
        Inputs: executable (str|Path) - the .dll / project capture() runs;
        project_root, stop_at_imported, exclude_paths - as TracebackHelper;
        dotnet (str) - the dotnet executable.
        Output: None.
        """
        super().__init__(executable, project_root, stop_at_imported, exclude_paths)
        self.dotnet = dotnet

    def command(self, *args) -> list[str]:
        """Inputs: args - program arguments. Output: list[str] - [dotnet, executable, *args]."""
        return [self.dotnet, self.executable, *map(str, args)]

    def parse(self, output: str) -> TraceReport | None:
        """
        Inputs: output (str) - stdout + stderr of the failed run.
        Output: TraceReport|None - the exception line (plus " ---> inner"
        lines) as the reason, the first stack as the frames and the outer
        exception's stack as a section; with no exception line, the first
        block of "at" lines with UNKNOWN_REASON; None when there is neither.
        """
        lines = [l.strip() for l in (output or "").splitlines()]
        start = next((i for i, l in enumerate(lines)
                      if self.REASON_RE.search(l) and not l.startswith("at ")), None)
        if start is None:
            i = next((i for i, l in enumerate(lines) if l.startswith("at ")), None)
            if i is None:
                return None
            reason = [self.UNKNOWN_REASON]
        else:
            reason = [self.relativize(lines[start])]
            i = start + 1
            while i < len(lines) and not lines[i].startswith("at "):
                if lines[i] and len(reason) < self.MAX_REASON_LINES:
                    reason.append(self.relativize(lines[i]))
                i += 1
            if i >= len(lines):              # no stack: the rest is not its message
                reason = reason[:1]

        frames, sections, current = [], [], None
        for line in lines[i:]:
            if line.startswith("at "):
                (current if current is not None else frames).append(self._frame(line))
            elif line == self.INNER_END:
                current = []
                sections.append(("Outer exception stack", current))
            elif line.startswith("---"):         # "--- End of stack trace from previous location ---"
                continue
            else:
                break
        return TraceReport(reason, frames, sections)

    def _frame(self, text: str) -> Frame:
        """
        Inputs: text (str) - one stripped "at ..." line.
        Output: Frame - the method (with its parameters), file and line.
        """
        m = self.FRAME_RE.match(text)
        if not m or not m.group("file"):
            return Frame(m.group("func") if m else text[3:].strip())
        file, line = m.group("file"), m.group("line")
        return Frame(m.group("func"), self.resolve_path(file), int(line), f"{file}:{line}")
    