import re

from .base_script_helper import BaseScriptHelper, CodeUnit


class LeanScriptHelper(BaseScriptHelper):
    """
    Lean 4 (.lean) without tree-sitter: Lean commands start at column 0, so
    the file is split with a line scanner that skips block comments.

    Reported declarations: def, abbrev, theorem, lemma, axiom, opaque,
    instance, example, structure, class, inductive, macro, syntax, notation,
    elab, ... Declarations inside `namespace X ... end X` (or a named
    `section X`) are children of that namespace, so the hierarchy is
    [[namespace, Foo], [theorem, bar]]. Anonymous `section` and `mutual`
    blocks are transparent. A doc comment, comments directly above, and
    @[attributes] are part of a declaration's unit. Structure fields and
    constructors stay inside their structure/inductive unit.

    Pseudo nodes for special_node(): "imports" (the `import` lines) and
    "main" (`def main`).
    """

    language = "lean"
    extensions = (".lean",)

    _MODIFIERS = (r"(?:(?:private|protected|noncomputable|partial|unsafe|nonrec|"
                  r"scoped|local)\s+)*")
    _ATTR = r"(?:@\[[^\n]*?\]\s*)?"

    _KINDS = {
        "def": "def", "abbrev": "abbrev", "theorem": "theorem", "lemma": "theorem",
        "axiom": "axiom", "opaque": "opaque", "instance": "instance",
        "example": "example", "structure": "structure", "class": "class",
        "inductive": "inductive", "class inductive": "inductive",
        "macro": "macro", "macro_rules": "macro", "syntax": "syntax",
        "notation": "notation", "infix": "notation", "infixl": "notation",
        "infixr": "notation", "prefix": "notation", "postfix": "notation",
        "elab": "elab", "declare_syntax_cat": "syntax", "initialize": "initialize",
    }

    _DECL_RE = re.compile(
        r"^" + _ATTR + _MODIFIERS +
        r"(?P<kw>class\s+inductive|" + "|".join(sorted(_KINDS, key=len, reverse=True)) + r")\b"
        r"(?P<rest>.*)$"
    )
    _SCOPE_RE = re.compile(r"^(?P<kw>namespace|section|mutual)\b\s*(?P<name>[^\s]*)")
    _END_RE = re.compile(r"^end\b")
    _OTHER_RE = re.compile(
        r"^(?:import|open|export|universe|variable|set_option|attribute|deriving\s+instance|"
        r"#\w+|local\s+notation|scoped\s+notation|initialize|builtin_initialize)\b"
    )
    _NAME_RE = re.compile(r"[^\s:(\[{⦃⟨]+")

    # ---- line scanning ---------------------------------------------------

    @staticmethod
    def _comment_depths(lines: list[str]) -> list[int]:
        """
        Inputs: lines (list[str]) - the file's lines.
        Output: list[int] - nesting depth of `/- -/` block comments at the
        START of each line (`--` line comments are skipped, so a `/-` inside
        one does not count).
        """
        depths, depth = [], 0
        for line in lines:
            depths.append(depth)
            i = 0
            while i < len(line):
                two = line[i:i + 2]
                if depth == 0 and two == "--":
                    break
                if two == "/-":
                    depth += 1
                    i += 2
                elif two == "-/" and depth > 0:
                    depth -= 1
                    i += 2
                else:
                    i += 1
        return depths

    def _commands(self, lines: list[str]) -> list[dict]:
        """
        Inputs: lines (list[str]).
        Output: list[dict] - every column-0 command outside comments:
        {"idx", "kind": "decl"|"scope"|"end"|"other", "kw", "name", "rest",
        "first"} where first is the 0-based index of its first line,
        counting a directly attached doc comment / comments / @[attributes].
        """
        depths = self._comment_depths(lines)

        def is_comment_line(i: int) -> bool:
            """Inputs: i (int) line index. Output: bool - comment, or inside a block comment."""
            s = lines[i].strip()
            return depths[i] > 0 or s.startswith("/-") or s.startswith("--")

        def is_attr_line(i: int) -> bool:
            """Inputs: i (int). Output: bool - a line that is only @[...]."""
            s = lines[i].strip()
            return s.startswith("@[") and s.endswith("]")

        cmds = []
        for i, line in enumerate(lines):
            if depths[i] > 0 or not line or line[0].isspace():
                continue
            if is_comment_line(i):
                continue

            m = self._DECL_RE.match(line)
            if m:
                cmd = {"kind": "decl", "kw": re.sub(r"\s+", " ", m.group("kw")),
                       "rest": m.group("rest")}
            elif self._SCOPE_RE.match(line):
                s = self._SCOPE_RE.match(line)
                cmd = {"kind": "scope", "kw": s.group("kw"), "name": s.group("name"), "rest": ""}
            elif self._END_RE.match(line):
                cmd = {"kind": "end", "kw": "end", "rest": ""}
            elif self._OTHER_RE.match(line) or is_attr_line(i):
                if is_attr_line(i):
                    continue                      # glued to the next command below
                cmd = {"kind": "other", "kw": "", "rest": ""}
            else:
                continue                          # continuation of the previous command

            first = i
            while first > 0 and (is_comment_line(first - 1) or is_attr_line(first - 1)):
                first -= 1
            cmd.update(idx=i, first=first)
            cmds.append(cmd)
        return cmds

    def _decl_name(self, cmd: dict) -> str:
        """
        Inputs: cmd (dict) - a "decl" command from _commands().
        Output: str - its name; an unnamed instance is named after its type
        ("Add Foo"), anything else unnamed is "<anonymous>"/the keyword.
        """
        kw, rest = cmd["kw"], cmd["rest"].strip()
        if kw == "example":
            return "example"
        m = self._NAME_RE.match(rest)
        if m and kw != "instance":
            return m.group(0)
        if kw == "instance":
            if m:                                   # instance foo : T
                return m.group(0)
            t = re.search(r":\s*(.+?)(?:\s+where\b|\s*:=|$)", rest)
            if t:
                return re.sub(r"\s+", " ", t.group(1)).strip()
        return "<anonymous>"

    # ---- main entry ------------------------------------------------------

    def definitions(self, script: str) -> list[CodeUnit]:
        """
        Inputs: script (str) - full .lean source.
        Output: list[CodeUnit] - namespaces/named sections and every
        declaration, in source order (a namespace before its children).
        A unit runs from its first attached comment/attribute line to the
        line before the next command (trailing blank/comment lines trimmed);
        a namespace/section runs to its matching `end`. Never raises on
        malformed Lean: unclosed scopes end at the last line.
        """
        lines = script.splitlines(keepends=True)
        if not lines:
            return []
        cmds = self._commands(lines)
        last_line = len(lines)

        def trim_end(first: int, upto: int) -> int:
            """
            Inputs: first (int) 0-based first line; upto (int) 0-based exclusive bound.
            Output: int - 1-based last line, with trailing blank lines removed.
            """
            end = upto
            while end - 1 > first and not lines[end - 1].strip():
                end -= 1
            return end

        units: list[CodeUnit] = []
        scope: list[dict] = []        # open namespace/section/mutual

        def named_scope() -> str:
            """Inputs: none. Output: str - dotted names of the open named scopes."""
            return ".".join(s["name"] for s in scope if s["name"])

        def emit(kind, name, first, end_line, parent, top):
            """Inputs: unit fields. Output: None; appends a CodeUnit."""
            units.append(CodeUnit(
                name=name, kind=kind, start_line=first + 1, end_line=end_line,
                text="".join(lines[first:end_line]), parent=parent, top_level=top,
            ))

        for n, cmd in enumerate(cmds):
            nxt_first = cmds[n + 1]["first"] if n + 1 < len(cmds) else last_line

            if cmd["kind"] == "scope":
                name = cmd["name"] if cmd["kw"] != "mutual" else ""
                scope.append({"kw": cmd["kw"], "name": name, "first": cmd["first"],
                              "parent": named_scope()})
            elif cmd["kind"] == "end":
                if scope:
                    s = scope.pop()
                    if s["name"]:
                        emit(s["kw"], s["name"], s["first"], cmd["idx"] + 1,
                             s["parent"], not s["parent"] and all(not x["name"] for x in scope))
            elif cmd["kind"] == "decl":
                end = trim_end(cmd["first"], nxt_first)
                parent = named_scope()
                emit(self._KINDS[cmd["kw"]], self._decl_name(cmd), cmd["first"], end,
                     parent, not parent)

        while scope:                                      # unclosed namespaces
            s = scope.pop()
            if s["name"]:
                emit(s["kw"], s["name"], s["first"], trim_end(s["first"], last_line),
                     s["parent"], not s["parent"])

        units.sort(key=lambda u: (u.start_line, -u.end_line))
        return units

    def special_node(self, name: str, script: str) -> dict | None:
        """
        Inputs: name (str) - "imports" or "main"; script (str).
        Output: dict|None - {"start","end","level","special"}. "imports" spans
        the `import` lines (end = 0 when there are none, so an added code
        lands at the top of the file); "main" is the `def main` unit.
        """
        lines = script.splitlines()
        if name == "imports":
            idx = [i + 1 for i, l in enumerate(lines) if re.match(r"import\s", l)]
            if not idx:
                return {"start": 1, "end": 0, "level": 0, "special": "imports"}
            return {"start": idx[0], "end": idx[-1], "level": 0, "special": "imports"}
        if name == "main":
            for u in self.definitions(script):
                if u.name == "main" and u.kind == "def" and not u.parent:
                    return {"start": u.start_line, "end": u.end_line,
                            "level": 0, "special": "main"}
        return None
