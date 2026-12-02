from .treesitter_script_helper import TreeSitterScriptHelper

import ast
import re
import subprocess
import sys
import venv
from dataclasses import dataclass
from pathlib import Path

from .traceback_helper import Frame, TraceReport, TracebackHelper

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



@dataclass
class PythonFrame(Frame):
    """
    A Python stack frame: Frame plus source (str) - the frame's source line
    as Python printed it under the File "..." line ("" when there is none).
    """
    source: str = ""


class PythonTracebackHelper(TracebackHelper):
    """
    Python traceback report, same interface as the other handlers:
    capture() runs a script, format() turns raw output into a report. Only
    the LAST traceback in the output is kept (earlier chained exceptions are
    dropped).

    mode="truncated" (default) - the TracebackHelper layout: reason first,
    innermost frame first, project frames with paths relative to
    project_root and their source line, library frames shortened to
    "[library] f (file.py:12)" and, with stop_at_imported, hidden except the
    library call the crash happened in:

        ZeroDivisionError: division by zero

        Traceback (most recent call first):
          stats/basic.py:12 in mean
            return total / len(xs)
          main.py:5 in <module>
            print(mean([]))

    mode="raw" - Python's own frame lines, outermost first, absolute paths,
    source lines and ^^^^ markers kept; stop_at_imported cuts at the first
    non-project frame.

    site-packages / dist-packages never count as project files (so a venv
    inside the project is external).
    """

    HEADER = "Traceback (most recent call first):"          # mode="truncated"
    RAW_HEADER = "Traceback (most recent call last):"        # Python's own, mode="raw"
    FRAME_RE = re.compile(r'^\s*File "(.+?)", line (\d+)(?:, in (.+))?\s*$')
    MARKER_RE = re.compile(r"^\s*[\^~]+\s*$")                # ^^^^ / ~~~~ under a source line
    EXTERNAL_DIRS = {"site-packages", "dist-packages"}
    MODES = ("truncated", "raw")

    def __init__(
        self,
        executable,
        project_root=None,
        stop_at_imported=False,
        exclude_paths=None,
        python=None,
        mode="truncated",
    ):
        """
        Inputs: executable (str|Path) - script to run; project_root (str|Path|None)
        - frames outside it count as imported (default cwd); stop_at_imported
        (bool) - hide non-project frames; exclude_paths (list|None) - folders
        always treated as external; python (str|None) - interpreter (default
        sys.executable); mode (str) - "truncated" (TracebackHelper layout) or
        "raw" (Python's own lines).
        Output: None. Raises ValueError for an unknown mode.
        """
        super().__init__(executable, project_root, stop_at_imported, exclude_paths)
        self.python = python or sys.executable
        self.mode = self._check_mode(mode)

    def _check_mode(self, mode):
        """Inputs: mode (str). Output: str - mode, if it is one of MODES (else ValueError)."""
        if mode not in self.MODES:
            raise ValueError(f"mode must be one of {self.MODES}, not {mode!r}")
        return mode

    # ---- running ---------------------------------------------------------

    def command(self, *args) -> list[str]:
        """Inputs: args - script arguments. Output: list[str] - [python, script, *args]."""
        return [self.python, self.executable, *map(str, args)]

    def capture(self, *args, stop_at_imported=None, mode=None, cwd=None, timeout=None) -> str:
        """
        Inputs: args - command-line arguments for the script; stop_at_imported
        (bool|None), mode (str|None) - override the instance settings; cwd,
        timeout - as TracebackHelper.capture_raw().
        Output: str - formatted traceback of the run (see format()).
        """
        raw = self.capture_raw(*args, cwd=cwd, timeout=timeout)
        if raw is None:
            return "RuntimeError: the program could not be run (tool missing or timed out)"
        return self.format(raw, stop_at_imported=stop_at_imported, mode=mode)

    # ---- formatting ------------------------------------------------------

    def format(self, output, stop_at_imported=None, mode=None) -> str:
        """
        Inputs: output (str) - raw stderr/stdout of a failed run;
        stop_at_imported (bool|None), mode (str|None) - override the instance
        settings.
        Output: str - the report in the chosen mode; the stripped input
        unchanged when no frame can be parsed.
        """
        mode = self.mode if mode is None else self._check_mode(mode)
        if mode == "raw":
            stop = self.stop_at_imported if stop_at_imported is None else stop_at_imported
            return self._format_raw(output or "", stop)
        return super().format(output, stop_at_imported)

    def _last_traceback(self, output):
        """
        Inputs: output (str).
        Output: list[str] - the lines after the last "Traceback (most recent
        call last):" header (all lines when there is none).
        """
        lines = output.splitlines()
        start = 0
        for i, line in enumerate(lines):
            if line.strip() == self.RAW_HEADER:
                start = i + 1
        return lines[start:]

    def parse(self, output: str) -> TraceReport | None:
        """
        Inputs: output (str) - raw output of a failed run.
        Output: TraceReport|None - the reason lines and the frames of the last
        traceback, innermost first (each with its source line); None when no
        frame is found.
        """
        frames, reason = [], []
        for line in self._last_traceback(output or ""):
            m = self.FRAME_RE.match(line)
            if m and not reason:
                frames.append(PythonFrame(
                    func=(m.group(3) or "").strip(),
                    path=self.resolve_path(m.group(1)),
                    line=int(m.group(2)),
                    where=f"{m.group(1)}:{m.group(2)}",
                ))
            elif not frames:
                continue                # noise before the first frame
            elif not reason and (line.startswith((" ", "\t")) or not line.strip()):
                if line.strip() and not frames[-1].source and not self.MARKER_RE.match(line):
                    frames[-1].source = line.strip()
            else:
                reason.append(line.rstrip())

        if not frames:
            return None
        while reason and not reason[-1].strip():
            reason.pop()
        reason = [self.relativize(l) for l in reason] or ["RuntimeError: unknown Python error"]
        return TraceReport(reason=reason, frames=frames[::-1])

    def frame_text(self, frame: Frame) -> str:
        """
        Inputs: frame (Frame).
        Output: str - TracebackHelper.frame_text(), plus the source line on a
        second line for a project frame.
        """
        text = super().frame_text(frame)
        source = getattr(frame, "source", "")
        if source and self.is_project_frame(frame):
            text += "\n    " + source
        return text

    def _format_raw(self, output, stop):
        """
        Inputs: output (str); stop (bool) - cut at the first non-project frame.
        Output: str - "<reason>\\n\\nTraceback (most recent call last):\\n  <frames>"
        with Python's own frame lines (the earlier PythonTracebackHandler
        output); the stripped input when no frame can be parsed.
        """
        frames, reason_lines = [], []
        for line in self._last_traceback(output):
            m = self.FRAME_RE.match(line)
            if m and not reason_lines:
                frames.append({"text": line.strip(), "path": self.resolve_path(m.group(1))})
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
            filtered = []
            for frame in frames:
                if frame["path"] is not None and not self.is_project_file(frame["path"]):
                    break
                filtered.append(frame)
            frames = filtered

        reason = "\n".join(reason_lines).strip() or "RuntimeError: unknown Python error"
        result = [reason, "", self.RAW_HEADER]
        result.extend(f"  {f['text']}" for f in frames)
        return "\n".join(result)

    # ---- paths -----------------------------------------------------------

    def resolve_path(self, text: str) -> Path | None:
        """
        Inputs: text (str) - path text from a File "..." line.
        Output: Path|None - resolved path (relative ones against the current
        folder, as Python printed them); None for "<string>", "<frozen ...>"
        or anything unresolvable.
        """
        text = (text or "").strip()
        if not text or text.startswith("<"):
            return None
        try:
            return Path(text).resolve()
        except (OSError, ValueError):
            return None

    def is_project_file(self, path: Path | None) -> bool:
        """
        Inputs: path (Path|None).
        Output: bool - under project_root, not excluded and not inside
        site-packages / dist-packages.
        """
        if path is None or self.EXTERNAL_DIRS & set(path.parts):
            return False
        return super().is_project_file(path)


# Older name, kept so existing imports keep working.
PythonTracebackHandler = PythonTracebackHelper
