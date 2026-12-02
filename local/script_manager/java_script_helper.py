from .traceback_helper import Frame, TraceReport, TracebackHelper
from .treesitter_script_helper import TreeSitterScriptHelper

import re
from pathlib import Path

class JavaScriptHelper(TreeSitterScriptHelper):
    """
    Java via tree-sitter-java: classes, interfaces, enums, records and
    annotation types are level-1 units (annotations and modifiers are part
    of the declaration); methods and constructors are reachable through
    definitions() with the enclosing type as parent.
    """

    language = "java"
    extensions = (".java",)

    grammar_module = "tree_sitter_java"
    pip_name = "tree-sitter-java"

    _KINDS = {
        "class_declaration": "class",
        "interface_declaration": "interface",
        "enum_declaration": "enum",
        "record_declaration": "record",
        "annotation_type_declaration": "annotation",
        "method_declaration": "method",
        "constructor_declaration": "constructor",
        "compact_constructor_declaration": "constructor",
    }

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
        Output: dict|None - start == end == the last `import ...;` line; if
        there is no import, the `package ...;` line; else 0 (insert at top).
        """
        if name != "imports":
            return None
        lines = script.splitlines()
        imports = [i for i, l in enumerate(lines, 1) if re.match(r"\s*import\s", l)]
        if imports:
            last = imports[-1]
        else:
            pkg = [i for i, l in enumerate(lines, 1) if re.match(r"\s*package\s", l)]
            last = pkg[0] if pkg else 0
        return {"start": last, "end": last, "level": 0, "special": "imports"}


class JavaTracebackHandler(TracebackHelper):
    """
    Crash report for a Java program, read from its stderr:

        Exception in thread "main" java.lang.IllegalStateException: bad total
            at com.demo.Cart.total(Cart.java:14)
            at com.demo.Main.main(Main.java:6)
        Caused by: java.lang.ArithmeticException: / by zero
            at com.demo.Price.unit(Price.java:9)
            at com.demo.Cart.total(Cart.java:12)
            ... 1 more

    becomes

        RuntimeError: java.lang.IllegalStateException: bad total
        Caused by: java.lang.ArithmeticException: / by zero

        Traceback (most recent call first):
          com/demo/Cart.java:14 in com.demo.Cart.total
          com/demo/Main.java:6 in com.demo.Main.main

        Caused by java.lang.ArithmeticException:
          com/demo/Price.java:9 in com.demo.Price.unit
          com/demo/Cart.java:12 in com.demo.Cart.total

    A frame's file is found from its class's package (com.demo.Cart ->
    <root>/com/demo/Cart.java), else by file name anywhere under
    project_root; JDK frames (java.base/...) are library frames. See
    TracebackHelper for the report layout.
    """

    EXCEPTION_RE = re.compile(
        r'^(?:Exception in thread "[^"]*"\s+)?(?P<exc>[\w.$]+(?:Exception|Error|Throwable)\b(?::.*)?)$'
    )
    NESTED_RE = re.compile(r"^(?P<kind>Caused by|Suppressed): (?P<exc>.+)$")
    SOURCE_RE = re.compile(r"^(?P<file>[^:()]+\.java):(?P<line>\d+)$")
    UNKNOWN_REASON = "RuntimeError: unknown Java runtime error"
    MAX_REASON_LINES = 5

    def __init__(self, executable, project_root=None, stop_at_imported=False,
                 exclude_paths=None, java="java"):
        """
        Inputs: executable (str|Path) - the class or .java file capture()
        runs; project_root, stop_at_imported, exclude_paths - as
        TracebackHelper; java (str) - the java executable.
        Output: None.
        """
        super().__init__(executable, project_root, stop_at_imported, exclude_paths)
        self.java = java

    def command(self, *args) -> list[str]:
        """Inputs: args - program arguments. Output: list[str] - [java, executable, *args]."""
        return [self.java, self.executable, *map(str, args)]

    def parse(self, output: str) -> TraceReport | None:
        """
        Inputs: output (str) - stderr of `java`.
        Output: TraceReport|None - the exception line (plus message lines and
        every "Caused by:" line) as the reason, its stack as the frames, and
        each "Caused by:" / "Suppressed:" stack as a section; with no exception
        line, the first block of "at" lines with UNKNOWN_REASON; None when
        there is neither.
        """
        lines = [l.strip() for l in (output or "").splitlines()]
        start = next((i for i, l in enumerate(lines) if self.EXCEPTION_RE.match(l)), None)
        if start is None:
            i = next((i for i, l in enumerate(lines) if l.startswith("at ")), None)
            if i is None:
                return None
            reason = [self.UNKNOWN_REASON]
        else:
            reason = ["RuntimeError: " + self.EXCEPTION_RE.match(lines[start]).group("exc")]
            i = start + 1
            while (i < len(lines) and not lines[i].startswith("at ")
                   and not self.NESTED_RE.match(lines[i])):
                if lines[i] and len(reason) < self.MAX_REASON_LINES:
                    reason.append(lines[i])
                i += 1

        frames, sections, current = [], [], None
        for line in lines[i:]:
            nested = self.NESTED_RE.match(line)
            if line.startswith("at "):
                (current if current is not None else frames).append(self._frame(line[3:]))
            elif nested:
                exc = nested.group("exc")
                if nested.group("kind") == "Caused by":
                    reason.append(f"Caused by: {exc}")
                current = []
                sections.append((f"{nested.group('kind')} {exc.split(':', 1)[0]}", current))
            elif line.startswith("...") or not line:
                continue                         # "... 2 more" / blank
            else:
                break                            # the stack trace is over
        return TraceReport([self.relativize(r) for r in reason], frames, sections)

    def _frame(self, text: str) -> Frame:
        """
        Inputs: text (str) - a frame without "at ":
        "java.base/java.util.Objects.checkIndex(Objects.java:385)",
        "app//com.demo.Main.main(Main.java:5)", "X.f(Native Method)".
        Output: Frame - the method, its source file (when found under
        project_root), line and "File.java:line".
        """
        call, _, src = text.rpartition("(")
        src = src.rstrip(")")
        prefix, _, func = call.rpartition("/")
        m = self.SOURCE_RE.match(src)
        if not m:
            return Frame(func or call, where=src)
        file, line = m.group("file"), int(m.group("line"))
        return Frame(func, self._find_source(func, file, prefix), line, f"{file}:{line}")

    def _find_source(self, func: str, file: str, prefix: str) -> Path | None:
        """
        Inputs: func (str) - "com.demo.Main.main"; file (str) - "Main.java";
        prefix (str) - class loader / module before the last "/" ("" for
        classes on the class path, "java.base" for the JDK).
        Output: Path|None - <root>/<package path>/<file> if it exists; else,
        for a class-path class, the first file of that name under
        project_root; None otherwise.
        """
        package = func.split(".")[:-2]           # drop Class and method
        candidate = self.project_root.joinpath(*package, file)
        if candidate.is_file():
            return candidate.resolve()
        if prefix and not prefix.startswith("app"):
            return None                          # a JDK / named module class
        try:
            return next((p.resolve() for p in self.project_root.rglob(file)
                         if not self.is_excluded(p.resolve())), None)
        except (OSError, ValueError):
            return None
  