import re

from .base_script_helper import BaseScriptHelper, CodeUnit

class GDScriptScriptHelper(BaseScriptHelper):
    EXTENSIONS = (".gd",)

    DECL_RE = re.compile(
        r"^(?P<indent>[ \t]*)(?P<decorators>(?:@[A-Za-z_]\w*(?:\([^)]*\))?[ \t]*\n)*)"
        r"(?P<decl>(?:static[ \t]+)?(?:func|signal|enum|class_name|class|var|const)"
        r"\b[^\n]*)",
        re.MULTILINE,
    )
    FUNC_RE = re.compile(r"^(?:static\s+)?func\s+([A-Za-z_]\w*)")
    SIGNAL_RE = re.compile(r"^signal\s+([A-Za-z_]\w*)")
    ENUM_RE = re.compile(r"^enum\s+([A-Za-z_]\w*)")
    CLASS_NAME_RE = re.compile(r"^class_name\s+([A-Za-z_]\w*)")
    CLASS_RE = re.compile(r"^class\s+([A-Za-z_]\w*)")
    VAR_RE = re.compile(r"^(?:@[\w()., \"=]+\s+)*(?:var)\s+([A-Za-z_]\w*)")
    CONST_RE = re.compile(r"^const\s+([A-Za-z_]\w*)")

    @staticmethod
    def _indent(line):
        return len(line) - len(line.lstrip(" \t"))

    @staticmethod
    def _declaration(line):
        stripped = line.strip()
        patterns = (
            ("function", GDScriptScriptHelper.FUNC_RE),
            ("signal", GDScriptScriptHelper.SIGNAL_RE),
            ("enum", GDScriptScriptHelper.ENUM_RE),
            ("class", GDScriptScriptHelper.CLASS_NAME_RE),
            ("class", GDScriptScriptHelper.CLASS_RE),
            ("variable", GDScriptScriptHelper.VAR_RE),
            ("constant", GDScriptScriptHelper.CONST_RE),
        )
        for kind, pattern in patterns:
            match = pattern.match(stripped)
            if match:
                return kind, match.group(1)
        return None

    def definitions(self, script):
        lines = script.splitlines()
        declarations = []
        for index, line in enumerate(lines):
            found = self._declaration(line)
            if found:
                declarations.append((index, self._indent(line), found[0], found[1]))

        units = []
        for position, (start, indent, kind, name) in enumerate(declarations):
            end = len(lines)
            for next_start, next_indent, _, _ in declarations[position + 1:]:
                if next_indent <= indent:
                    end = next_start
                    break

            # A class declaration owns its indented declarations. Top-level
            # methods remain independent units.
            parent = None
            for previous in reversed(declarations[:position]):
                prev_start, prev_indent, prev_kind, prev_name = previous
                if prev_kind == "class" and prev_indent < indent:
                    parent = prev_name
                    break

            text = "\n".join(lines[start:end]).rstrip()
            units.append(
                CodeUnit(
                    name=name,
                    kind=kind,
                    start_line=start + 1,
                    end_line=end,
                    text=text,
                    parent=parent,
                    top_level=parent is None,
                )
            )
        return units

    def special_node(self, name, script):
        for unit in self.definitions(script):
            if unit.name == name:
                return unit
        return None
