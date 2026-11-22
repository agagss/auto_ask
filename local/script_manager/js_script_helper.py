from .treesitter_script_helper import TreeSitterScriptHelper
import re
import subprocess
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






class JSTracebackHandler:
    def __init__(
        self,
        script,
        project_root=None,
        stop_at_imported=False,
        exclude_paths=None,
        node="node",
    ):
        self.script = str(Path(script).resolve())
        self.project_root = Path(
            project_root or Path.cwd()
        ).resolve()
        self.stop_at_imported = stop_at_imported
        self.exclude_paths = [
            Path(p).resolve() for p in (exclude_paths or [])
        ]
        self.node = node

    def capture(self, *args, stop_at_imported=None) -> str:
        stop = (
            self.stop_at_imported
            if stop_at_imported is None
            else stop_at_imported
        )

        result = subprocess.run(
            [self.node, self.script, *map(str, args)],
            capture_output=True,
            text=True,
        )

        output = result.stdout + "\n" + result.stderr

        return self.format(output, stop_at_imported=stop)

    def format(self, output, stop_at_imported=None) -> str:
        stop = (
            self.stop_at_imported
            if stop_at_imported is None
            else stop_at_imported
        )

        reason = "RuntimeError: unknown JavaScript runtime error"
        frames = []

        for line in output.splitlines():
            text = line.strip()

            # Typical Node.js error:
            # TypeError: Cannot read properties of undefined
            if (
                reason == "RuntimeError: unknown JavaScript runtime error"
                and re.match(
                    r"^[A-Za-z_$][\w.$]*Error:",
                    text,
                )
            ):
                reason = text

            frame = self._parse_frame(text)
            if frame is not None:
                frames.append(frame)

        if stop:
            frames = self._filter_frames(frames)

        lines = [
            reason,
            "",
            "Traceback (most recent call last):",
        ]
        lines.extend(f"  {frame['text']}" for frame in frames)

        return "\n".join(lines)

    @staticmethod
    def _parse_frame(text):
        if not text.startswith("at "):
            return None

        # Handles:
        #   at foo (/project/file.js:12:5)
        #   at /project/file.js:12:5
        #   at file:///project/file.js:12:5
        match = re.search(
            r"\(?((?:file://)?[^()\s]+):(\d+):(\d+)\)?$",
            text,
        )

        if not match:
            return {
                "text": text,
                "path": None,
            }

        location = match.group(1)
        path = JSTracebackHandler._resolve_path(location)

        return {
            "text": text,
            "path": path,
        }

    @staticmethod
    def _resolve_path(location):
        try:
            if location.startswith("file://"):
                parsed = urlparse(location)
                location = unquote(parsed.path)

                # Windows file URLs can have /C:/... paths.
                if re.match(r"^/[A-Za-z]:/", location):
                    location = location[1:]

            path = Path(location)

            if not path.is_absolute():
                return None

            return path.resolve()

        except (OSError, ValueError):
            return None

    def _filter_frames(self, frames):
        filtered = []

        for frame in frames:
            path = frame["path"]

            # Preserve frames whose source cannot be classified.
            if path is None:
                filtered.append(frame)
                continue

            if self._is_excluded(path):
                break

            if not self._is_project_file(path):
                break

            filtered.append(frame)

        return filtered

    def _is_project_file(self, path):
        try:
            path.relative_to(self.project_root)
            return True
        except ValueError:
            return False

    def _is_excluded(self, path):
        for excluded in self.exclude_paths:
            try:
                path.relative_to(excluded)
                return True
            except ValueError:
                if path == excluded:
                    return True

        return False
    