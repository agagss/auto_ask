import importlib

from .base_script_helper import BaseScriptHelper, CodeUnit


class TreeSitterScriptHelper(BaseScriptHelper):
    """
    Shared engine for every language: parse with tree-sitter, then walk the
    syntax tree and report each declaration the language subclass recognises.

    A subclass sets:
      grammar_module / pip_name   - the tree-sitter-<lang> package
      wrapper_types      - nodes that merely wrap a declaration and belong to
                           it (decorated_definition, export_statement,
                           template_declaration, ...). The unit's text
                           includes them, and a declaration under them is
                           still level-1.
      transparent_types  - containers whose children are still level-1
                           (C++/C# namespaces, `extern "C"`, #ifdef blocks).
      leading_types      - extra sibling nodes glued in front of a unit, in
                           addition to comments (Rust #[attributes]).
      semicolon_after    - node types whose following `;` joins the unit.
    and implements _describe(node, src) -> (kind, name[, parent]) | None.
    Optionally _container_name() and _extent_node().
    """

    grammar_module = ""
    grammar_function = "language"
    pip_name = ""

    wrapper_types: tuple = ()
    transparent_types: tuple = ()
    leading_types: tuple = ()
    semicolon_after: tuple = ()

    def __init__(self):
        """
        Inputs: none.
        Output: None. The parser is created lazily on first use, so a
        missing grammar package only fails for that language.
        """
        self._parser = None

    # ---- hooks for subclasses -------------------------------------------

    def _describe(self, node, src: bytes):
        """
        Inputs: node (tree-sitter Node); src (bytes) - the source.
        Output: (kind, name) or (kind, name, parent_dotted_name) if `node`
        is a declaration to report, else None.
        """
        raise NotImplementedError

    def _container_name(self, node, src: bytes):
        """
        Inputs: node (Node); src (bytes).
        Output: str|None - for transparent containers that add a naming
        scope (a namespace), its name; None otherwise.
        """
        return None

    def _extent_node(self, node):
        """
        Inputs: node (Node) - a declaration node.
        Output: Node - the outermost wrapper (decorated_definition,
        export_statement, ...) whose range is the unit's real extent.
        """
        cur = node
        while cur.parent is not None and cur.parent.type in self.wrapper_types:
            cur = cur.parent
        return cur

    # ---- parser ----------------------------------------------------------

    def _get_parser(self):
        """
        Inputs: none.
        Output: tree_sitter.Parser for this language (created once).
        Raises ImportError with the pip command if tree-sitter or the
        grammar package is not installed.
        """
        if self._parser is not None:
            return self._parser

        try:
            from tree_sitter import Language, Parser

            module = importlib.import_module(self.grammar_module)
        except ImportError as e:
            raise ImportError(
                f"{self.language} support needs: "
                f"pip install tree-sitter {self.pip_name}"
            ) from e

        language = Language(getattr(module, self.grammar_function)())

        try:
            parser = Parser(language)
        except TypeError:
            parser = Parser()
            parser.language = language

        self._parser = parser
        return parser

    # ---- small helpers ---------------------------------------------------

    @staticmethod
    def _text(src: bytes, node) -> str:
        """
        Inputs: src (bytes); node (Node) or None.
        Output: str - the node's source text ("" for None).
        """
        if node is None:
            return ""
        return src[node.start_byte:node.end_byte].decode("utf-8", errors="replace")

    def _field_text(self, node, field: str, src: bytes) -> str:
        """
        Inputs: node (Node); field (str) - grammar field name; src (bytes).
        Output: str - text of that child field ("" if absent).
        """
        return self._text(src, node.child_by_field_name(field))

    def _is_leading(self, sib, current, src: bytes) -> bool:
        """
        Inputs: sib (Node) - previous sibling; current (Node) - the node
        directly after it; src (bytes).
        Output: bool - True if `sib` is a comment/attribute that sits on its
        own line(s) directly above `current` (no blank line between).
        """
        if "comment" not in sib.type and sib.type not in self.leading_types:
            return False

        if sib.end_point[0] + 1 < current.start_point[0]:
            return False

        line_start = src.rfind(b"\n", 0, sib.start_byte) + 1
        return src[line_start:sib.start_byte].strip() == b""

    def _make_unit(
        self,
        node,
        src: bytes,
        kind: str,
        name: str,
        parent: str,
        top: bool,
    ) -> CodeUnit:
        """
        Inputs: node (Node) - the declaration; src (bytes); kind, name,
        parent (str); top (bool) - level-1 flag.
        Output: CodeUnit with the full extent: wrappers, directly attached
        leading comments/attributes, whole lines, and a trailing `;` where
        the language needs one.
        """
        extent = self._extent_node(node)

        first = extent
        sib = extent.prev_sibling
        while sib is not None and self._is_leading(sib, first, src):
            first = sib
            sib = sib.prev_sibling

        start = first.start_byte
        line_start = src.rfind(b"\n", 0, start) + 1
        if src[line_start:start].strip() == b"":
            start = line_start

        last = extent
        nxt = extent.next_sibling
        if (
            extent.type in self.semicolon_after
            and nxt is not None
            and nxt.type == ";"
        ):
            last = nxt

        start_row = first.start_point[0]
        end_row, end_col = last.end_point
        if end_col == 0 and end_row > start_row:
            end_row -= 1

        return CodeUnit(
            name=name or "<anonymous>",
            kind=kind,
            start_line=start_row + 1,
            end_line=end_row + 1,
            text=src[start:last.end_byte].decode("utf-8", errors="replace"),
            parent=parent,
            top_level=top,
        )

    # ---- main entry ------------------------------------------------------

    def definitions(self, script: str) -> list[CodeUnit]:
        """
        Inputs: script (str) - full source text.
        Output: list[CodeUnit] - every declaration recognised by _describe
        at any depth, in source order. A declaration is top_level only if
        it is reached from the root through wrapper/transparent nodes
        alone. Parse errors never raise: tree-sitter recovers and the
        intact parts are still reported.
        """
        src = script.encode("utf-8")
        root = self._get_parser().parse(src).root_node

        out: list[CodeUnit] = []

        # Explicit stack: deep syntax trees must not hit Python's recursion
        # limit. Children are pushed reversed so pops come in source order.
        stack = [(root, (), True)]

        while stack:
            node, scope, top = stack.pop()

            desc = self._describe(node, src) if node.is_named else None

            if desc:
                kind, name, *rest = desc

                if rest and rest[0]:
                    scope = tuple(p for p in rest[0].split(".") if p)

                out.append(
                    self._make_unit(node, src, kind, name, ".".join(scope), top)
                )

                child_scope = scope + (name,)
                child_top = False

            else:
                child_scope = scope
                cname = self._container_name(node, src) if node.is_named else None
                if cname:
                    child_scope = scope + tuple(
                        p for p in cname.replace("::", ".").split(".") if p
                    )

                child_top = top and (
                    node.parent is None
                    or node.type in self.transparent_types
                    or node.type in self.wrapper_types
                )

            for child in reversed(node.children):
                stack.append((child, child_scope, child_top))

        return out
