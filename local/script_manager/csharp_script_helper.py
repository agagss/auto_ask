from .treesitter_script_helper import TreeSitterScriptHelper
import re
import subprocess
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




class CSharpTracebackHandler:
    def __init__(
        self,
        executable,
        project_root=None,
        stop_at_imported=False,
        exclude_paths=None,
        dotnet="dotnet",
    ):
        self.executable = str(executable)
        self.project_root = Path(
            project_root or Path.cwd()
        ).resolve()
        self.stop_at_imported = stop_at_imported
        self.exclude_paths = [
            Path(p).resolve() for p in (exclude_paths or [])
        ]
        self.dotnet = dotnet

    def capture(self, *args, stop_at_imported=None) -> str:
        stop = (
            self.stop_at_imported
            if stop_at_imported is None
            else stop_at_imported
        )

        result = subprocess.run(
            [self.dotnet, self.executable, *map(str, args)],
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
        reason = "Error: unknown C# error"
        frames = []

        for line in lines:
            text = line.strip()

            if not frames and re.search(
                r"\b[\w.]+(?:Exception|Error|Fault):",
                text,
            ):
                reason = text

            # Typical C# stack frame:
            # at Namespace.Class.Method() in /project/File.cs:line 42
            if text.startswith("at "):
                match = re.search(
                    r"\bat\s+(.+?)(?:\s+in\s+(.+?):line\s+(\d+))?$",
                    text,
                )

                if match:
                    frames.append({
                        "text": text,
                        "path": (
                            Path(match.group(2)).resolve()
                            if match.group(2)
                            else None
                        ),
                    })

        if stop:
            frames = self._filter_frames(frames)

        result = [reason, "", "Traceback (most recent call last):"]
        result.extend(f"  {f['text']}" for f in frames)

        return "\n".join(result)

    def _filter_frames(self, frames):
        filtered = []

        for frame in frames:
            path = frame["path"]

            if path is None:
                # No source path available; classification is uncertain.
                filtered.append(frame)
                continue

            if self._is_excluded(path) or not self._is_project_file(path):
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


    