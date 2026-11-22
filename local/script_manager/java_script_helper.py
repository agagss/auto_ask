from .treesitter_script_helper import TreeSitterScriptHelper

import re
import subprocess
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
    
class JavaTracebackHandler:
    def __init__(
        self,
        executable,
        project_root=None,
        stop_at_imported=False,
        exclude_paths=None,
        java="java",
    ):
        self.executable = str(executable)
        self.project_root = Path(
            project_root or Path.cwd()
        ).resolve()
        self.stop_at_imported = stop_at_imported
        self.exclude_paths = [
            Path(path).resolve()
            for path in (exclude_paths or [])
        ]
        self.java = java

    def capture(self, *args, stop_at_imported=None) -> str:
        stop = (
            self.stop_at_imported
            if stop_at_imported is None
            else stop_at_imported
        )

        result = subprocess.run(
            [self.java, self.executable, *map(str, args)],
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

        lines = output.splitlines()
        reason = "RuntimeError: unknown Java runtime error"
        frames = []

        for line in lines:
            text = line.strip()

            # Example: java.lang.ArithmeticException: / by zero
            if not frames and re.match(
                r"^[\w.$]+(?:Exception|Error)(?::|$)", text
            ):
                reason = f"RuntimeError: {text}"

            # Example: at com.example.Main.calculate(Main.java:12)
            if text.startswith("at "):
                match = re.search(
                    r"\((.+\.java):(\d+)\)$",
                    text,
                )

                frames.append({
                    "text": text,
                    "file": match.group(1) if match else None,
                    "line": int(match.group(2)) if match else None,
                })

        if stop:
            frames = self._filter_frames(frames)

        result = [
            reason,
            "",
            "Traceback (most recent call last):",
        ]
        result.extend(f"  {frame['text']}" for frame in frames)

        return "\n".join(result)

    def _filter_frames(self, frames):
        filtered = []

        for frame in frames:
            filename = frame["file"]

            # Native, generated, or source-less frame.
            if filename is None:
                filtered.append(frame)
                continue

            path = self._find_source(filename)

            # If source cannot be located, preserve the frame rather
            # than incorrectly classifying it as external.
            if path is None:
                filtered.append(frame)
                continue

            if self._is_excluded(path):
                break

            if not self._is_project_file(path):
                break

            filtered.append(frame)

        return filtered

    def _find_source(self, filename):
        """Resolve a Java stack-trace filename against the project tree."""
        try:
            matches = list(self.project_root.rglob(filename))
            return matches[0].resolve() if matches else None
        except (OSError, ValueError):
            return None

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

  