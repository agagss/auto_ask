import re

from .c_script_helper import CScriptHelper, CTracebackHandler


class CppScriptHelper(CScriptHelper):
    """
    C++ via tree-sitter-cpp: everything CScriptHelper finds plus classes,
    templates (the `template<...>` header is part of the unit), and
    functions inside `extern "C" { }` blocks.

    Namespaces are transparent: their functions and classes are level-1
    units and their qualified parent shows up in CodeUnit.parent. Methods
    defined inside a class (or as `Class::method` outside) are available
    through definitions().
    """

    language = "cpp"
    extensions = (
        ".cc", ".cpp", ".cxx", ".c++",
        ".h", ".hh", ".hpp", ".hxx", ".h++",
        ".cu", ".cuh", ".ino",
    )

    grammar_module = "tree_sitter_cpp"
    pip_name = "tree-sitter-cpp"

    wrapper_types = ("declaration", "type_definition", "template_declaration")
    transparent_types = CScriptHelper.transparent_types + (
        "linkage_specification",
        "declaration_list",
        "namespace_definition",
    )
    semicolon_after = CScriptHelper.semicolon_after + ("class_specifier",)

    class_types = {
        **CScriptHelper.class_types,
        "class_specifier": "class",
    }

    def _container_name(self, node, src):
        """
        Inputs: node (Node); src (bytes).
        Output: str|None - the namespace name ("a::b" for nested
        namespaces) for namespace_definition nodes, else None.
        """
        if node.type == "namespace_definition":
            return self._field_text(node, "name", src) or None
        return None


class CppTracebackHandler(CTracebackHandler):
    """
    CTracebackHandler plus the C++ runtime's own messages. An uncaught
    exception ("terminate called after throwing an instance of 'T'" /
    "what(): ...") becomes the reason, and because the C++ runtime calls
    std::terminate before unwinding, gdb's backtrace still shows the frame
    that threw. Also reads "terminate called without an active exception"
    and "pure virtual method called".
    """

    TERMINATE_RE = re.compile(r"terminate called after throwing an instance of '(?P<type>.+)'")
    WHAT_RE = re.compile(r"^\s*what\(\):\s*(?P<what>.*)$")

    def _exception_reason(self, lines: list[str]) -> str | None:
        """
        Inputs: lines (list[str]) - the program's output (or gdb's).
        Output: str|None - "RuntimeError: uncaught exception <type>: <what>"
        and similar for the other std::terminate messages; None otherwise.
        """
        for i, line in enumerate(lines):
            m = self.TERMINATE_RE.search(line)
            if m:
                what = ""
                for nxt in lines[i + 1:i + 3]:
                    w = self.WHAT_RE.match(nxt)
                    if w:
                        what = w.group("what").strip()
                        break
                return (f"RuntimeError: uncaught exception {m.group('type')}"
                        + (f": {self.relativize(what)}" if what else ""))
            if "terminate called without an active exception" in line:
                return ("RuntimeError: std::terminate called without an active exception "
                        "(e.g. a joinable std::thread was destroyed, or `throw;` outside a catch)")
            if "pure virtual method called" in line:
                return ("RuntimeError: pure virtual method called (a virtual call in a "
                        "constructor/destructor, or on a destroyed object)")
        return None
