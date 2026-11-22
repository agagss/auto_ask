from .treesitter_script_helper import TreeSitterScriptHelper

import ast
import re
import subprocess
import sys
import venv
from pathlib import Path

# import name -> pip name, for packages whose two names differ.
IMPORT_TO_PIP = {
    "cv2": "opencv-python",
    "PIL": "pillow",
    "sklearn": "scikit-learn",
    "skimage": "scikit-image",
    "yaml": "pyyaml",
    "bs4": "beautifulsoup4",
    "dotenv": "python-dotenv",
    "dateutil": "python-dateutil",
    "serial": "pyserial",
    "OpenSSL": "pyopenssl",
    "Crypto": "pycryptodome",
    "jwt": "pyjwt",
    "docx": "python-docx",
    "pptx": "python-pptx",
    "fitz": "pymupdf",
    "attr": "attrs",
    "magic": "python-magic",
    "git": "gitpython",
    "usb": "pyusb",
    "zmq": "pyzmq",
    "google.protobuf": "protobuf",
}

PKG_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
MISSING_RE = re.compile(r"No module named '([^'.]+)")


class VenvHelper:
    """
    Builds a throwaway virtualenv, finds the third-party packages a set of
    scripts import, and pip-installs them into it, so LLM-written code is
    tested without touching the host environment.
    """

    def __init__(
        self,
        venv_dir: str | Path,
        base_dir: str | Path,
        pip_timeout: int = 600,
        allowlist: set[str] | None = None,
        extra_map: dict[str, str] | None = None,
    ):
        """
        Inputs: venv_dir (str|Path) - where the venv lives; base_dir (str|Path) -
        folder holding the generated files (used to recognise local modules);
        pip_timeout (int, sec) - cap per pip call; allowlist (set[str]|None) -
        if given, only these pip names may be installed; extra_map (dict|None) -
        extra import-name -> pip-name entries.
        Output: None.
        """
        self.venv_dir = Path(venv_dir).resolve()
        self.base_dir = Path(base_dir).resolve()
        self.pip_timeout = pip_timeout
        self.allowlist = {a.lower() for a in allowlist} if allowlist else None
        self.import_map = {**IMPORT_TO_PIP, **(extra_map or {})}
        self.installed: set[str] = set()
        self.failed: set[str] = set()

    @property
    def python(self) -> Path:
        """Inputs: none. Output: Path - the venv's python executable."""
        sub = "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
        return self.venv_dir / sub

    def ensure_venv(self) -> Path:
        """
        Inputs: none.
        Output: Path - the venv's python; the venv (with pip) is created first
        if it does not exist yet.
        """
        if not self.python.exists():
            print(f"[Venv] Creating {self.venv_dir}")
            venv.EnvBuilder(with_pip=True, clear=False).create(self.venv_dir)
        return self.python

    def _local_modules(self) -> set[str]:
        """
        Inputs: none.
        Output: set[str] - top-level names of .py files and packages under
        base_dir, so the LLM's own modules are never pip-installed.
        """
        names = set()
        for p in self.base_dir.rglob("*.py"):
            if self.venv_dir in p.parents:
                continue
            names.add(p.stem)
            rel = p.relative_to(self.base_dir)
            if len(rel.parts) > 1:
                names.add(rel.parts[0])
        return names

    def detect_imports(self, paths: list[Path]) -> set[str]:
        """
        Inputs: paths (list[Path]) - python files to scan.
        Output: set[str] - top-level third-party module names they import
        (stdlib, relative and local-module imports removed). Unreadable or
        unparsable files are skipped.
        """
        local = self._local_modules()
        found = set()
        for path in paths:
            try:
                tree = ast.parse(Path(path).read_text(encoding="utf-8"))
            except (OSError, SyntaxError, UnicodeDecodeError):
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    found.update(a.name.split(".")[0] for a in node.names)
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    found.add(node.module.split(".")[0])
        return {
            m for m in found
            if m not in sys.stdlib_module_names and m not in local and m != "__future__"
        }

    def pip_name(self, module: str) -> str:
        """Inputs: module (str) - import name. Output: str - pip package name."""
        return self.import_map.get(module, module)

    def _pip(self, args: list[str]) -> subprocess.CompletedProcess:
        """
        Inputs: args (list[str]) - arguments after `pip`.
        Output: CompletedProcess - captured result of the venv's pip.
        """
        return subprocess.run(
            [str(self.python), "-m", "pip", "--disable-pip-version-check", *args],
            capture_output=True, text=True, timeout=self.pip_timeout,
        )

    def install(self, pip_names: set[str]) -> set[str]:
        """
        Inputs: pip_names (set[str]) - packages to install.
        Output: set[str] - names that could NOT be installed (invalid name,
        not allowlisted, or pip failed). Already-installed ones are skipped.
        Tries one batch first, then one package at a time.
        """
        todo = set()
        bad = set()
        for n in pip_names - self.installed:
            if n in self.failed or not PKG_NAME_RE.match(n):
                bad.add(n)
            elif self.allowlist is not None and n.lower() not in self.allowlist:
                print(f"[Venv] '{n}' is not in the allowlist; skipping.")
                bad.add(n)
            else:
                todo.add(n)
        if not todo:
            return bad

        self.ensure_venv()
        print(f"[Venv] Installing: {', '.join(sorted(todo))}")
        try:
            if self._pip(["install", "-q", *sorted(todo)]).returncode == 0:
                self.installed |= todo
                return bad
            for n in sorted(todo):
                res = self._pip(["install", "-q", n])
                if res.returncode == 0:
                    self.installed.add(n)
                else:
                    print(f"[Venv] Could not install '{n}': {res.stderr.strip()[-200:]}")
                    self.failed.add(n)
                    bad.add(n)
        except subprocess.TimeoutExpired:
            print(f"[Venv] pip timed out after {self.pip_timeout}s")
            self.failed |= todo - self.installed
            bad |= todo - self.installed
        return bad

    def prepare(self, paths: list[Path]) -> set[str]:
        """
        Inputs: paths (list[Path]) - scripts about to be run.
        Output: set[str] - pip names that failed to install. Creates the venv
        and installs every detected third-party import.
        """
        self.ensure_venv()
        needed = {self.pip_name(m) for m in self.detect_imports(paths)}
        return self.install(needed)

    def install_from_stderr(self, stderr: str) -> bool:
        """
        Inputs: stderr (str) - output of a failed run.
        Output: bool - True if a package named in a ModuleNotFoundError was
        newly installed (so re-running is worthwhile). Catches imports static
        analysis missed, such as importlib or __import__ calls.
        """
        mods = set(MISSING_RE.findall(stderr))
        names = {self.pip_name(m) for m in mods} - self.installed - self.failed
        if not names:
            return False
        return len(self.install(names)) < len(names)


class PythonScriptHelper(TreeSitterScriptHelper):
    """
    Python via tree-sitter-python: functions and classes (decorators and
    leading comments included), plus every nested method/function through
    definitions().
    """

    language = "python"
    extensions = (".py", ".pyw", ".pyi")

    grammar_module = "tree_sitter_python"
    pip_name = "tree-sitter-python"

    wrapper_types = ("decorated_definition",)

    def _describe(self, node, src):
        """
        Inputs: node (Node); src (bytes).
        Output: ("function"|"class", name) for def/class nodes, else None.
        """
        if node.type == "function_definition":
            kind = "function"
        elif node.type == "class_definition":
            kind = "class"
        else:
            return None

        name = self._field_text(node, "name", src)
        return (kind, name) if name else None

    def special_node(self, name, script):
        """
        Inputs: name (str) - "imports" or "main"; script (str).
        Output: dict|None - "imports": start == end == last import line (0 if
        none); "main": the `if __name__ == "__main__":` block.
        """
        try:
            tree = ast.parse(script)
        except SyntaxError:
            tree = None

        if name == "imports":
            if tree is not None:
                ends = [x.end_lineno for x in tree.body
                        if isinstance(x, (ast.Import, ast.ImportFrom))]
            else:
                ends = [i for i, l in enumerate(script.splitlines(), 1)
                        if re.match(r"(import|from)\s", l)]
            last = max(ends) if ends else 0
            return {"start": last, "end": last, "level": 0, "special": "imports"}

        if name == "main" and tree is not None:
            for x in tree.body:
                if (isinstance(x, ast.If) and isinstance(x.test, ast.Compare)
                        and isinstance(x.test.left, ast.Name)
                        and x.test.left.id == "__name__"):
                    return {"start": x.lineno, "end": x.end_lineno,
                            "level": 0, "special": "main"}
        return None



class PythonTracebackHandler:
    """
    Same interface as the C / C# / Java / JS handlers: capture() runs a script,
    format() turns raw output into a trimmed traceback. Only the LAST traceback
    in the output is kept (earlier chained exceptions are dropped). Source
    lines and ^^^^ markers stay attached to their frame.
    """

    HEADER = "Traceback (most recent call last):"
    FRAME_RE = re.compile(r'^\s*File "(.+?)", line (\d+)(?:, in (.+))?\s*$')
    EXTERNAL_DIRS = {"site-packages", "dist-packages"}

    def __init__(
        self,
        executable,
        project_root=None,
        stop_at_imported=False,
        exclude_paths=None,
        python=None,
    ):
        """
        Inputs: executable (str|Path) - script to run; project_root (str|Path|None)
        - frames outside it count as imported (default cwd); stop_at_imported
        (bool) - cut the traceback at the first non-project frame;
        exclude_paths (list|None) - folders always treated as external;
        python (str|None) - interpreter (default sys.executable).
        Output: None.
        """
        self.executable = str(executable)
        self.project_root = Path(project_root or Path.cwd()).resolve()
        self.stop_at_imported = stop_at_imported
        self.exclude_paths = [Path(p).resolve() for p in (exclude_paths or [])]
        self.python = python or sys.executable

    def capture(self, *args, stop_at_imported=None) -> str:
        """
        Inputs: args - command-line arguments for the script;
        stop_at_imported (bool|None) - overrides the instance setting.
        Output: str - formatted traceback of the run (see format()).
        """
        stop = self.stop_at_imported if stop_at_imported is None else stop_at_imported
        result = subprocess.run(
            [self.python, self.executable, *map(str, args)],
            capture_output=True,
            text=True,
        )
        return self.format(result.stdout + "\n" + result.stderr, stop_at_imported=stop)

    def format(self, output, stop_at_imported=None) -> str:
        """
        Inputs: output (str) - raw stderr/stdout of a failed run;
        stop_at_imported (bool|None) - overrides the instance setting.
        Output: str - "<reason>\\n\\nTraceback (most recent call last):\\n  <frames>".
        If no frame can be parsed, the stripped input is returned unchanged.
        """
        stop = self.stop_at_imported if stop_at_imported is None else stop_at_imported

        lines = output.splitlines()
        start = 0
        for i, line in enumerate(lines):
            if line.strip() == self.HEADER:
                start = i + 1          # keep only the last traceback

        frames, reason_lines = [], []
        for line in lines[start:]:
            m = self.FRAME_RE.match(line)
            if m and not reason_lines:
                frames.append({"text": line.strip(), "path": self._resolve_path(m.group(1))})
            elif not frames:
                continue                # noise before the first frame
            elif not reason_lines and (line.startswith((" ", "\t")) or not line.strip()):
                if line.strip():
                    frames[-1]["text"] += "\n" + line.rstrip()   # source line / ^^^^
            else:
                reason_lines.append(line.rstrip())

        if not frames:
            return output.strip()

        if stop:
            frames = self._filter_frames(frames)

        reason = "\n".join(reason_lines).strip() or "RuntimeError: unknown Python error"
        result = [reason, "", self.HEADER]
        result.extend(f"  {f['text']}" for f in frames)
        return "\n".join(result)

    @staticmethod
    def _resolve_path(location):
        """
        Inputs: location (str) - path text from a File "..." line.
        Output: Path|None - resolved path; None for "<string>", "<frozen ...>"
        or anything unresolvable.
        """
        if location.startswith("<"):
            return None
        try:
            return Path(location).resolve()
        except (OSError, ValueError):
            return None

    def _filter_frames(self, frames):
        """
        Inputs: frames (list[dict]) - parsed frames, outermost first.
        Output: list[dict] - frames up to (not including) the first excluded or
        non-project frame. Frames with no known path are kept.
        """
        filtered = []
        for frame in frames:
            path = frame["path"]
            if path is None:
                filtered.append(frame)
                continue
            if self._is_excluded(path) or not self._is_project_file(path):
                break
            filtered.append(frame)
        return filtered

    def _is_project_file(self, path):
        """
        Inputs: path (Path).
        Output: bool - True if under project_root and not inside site-packages /
        dist-packages (so a venv located in the project still counts as external).
        """
        if self.EXTERNAL_DIRS & set(path.parts):
            return False
        try:
            path.relative_to(self.project_root)
            return True
        except ValueError:
            return False

    def _is_excluded(self, path):
        """
        Inputs: path (Path).
        Output: bool - True if path is, or is inside, one of exclude_paths.
        """
        for excluded in self.exclude_paths:
            if path == excluded or excluded in path.parents:
                return True
        return False