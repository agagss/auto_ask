import os
import re
import shutil
import subprocess
from pathlib import Path

from agents.pipeline_agent import PipelineAgent
from llm.protocols.godot_protocol import GODOT_AGENT_PROMPT

class GodotAgent(PipelineAgent):
    AGENT_PROMPT = GODOT_AGENT_PROMPT
    PROJECT_EXTS = (".gd", ".tscn", ".tres", ".godot", ".gdshader")
    OUTLINE_EXTS = (".gd",)
    TEST_SUFFIX = ".gd"
    SKIP_DIRS = PipelineAgent.SKIP_DIRS | {".godot", ".import", "addons"}

    MAIN_SCENE_RE = re.compile(
        r'^\s*run/main_scene\s*=\s*"([^"]+)"',
        re.MULTILINE,
    )
    # A line of Godot output that means the run failed even with exit code 0.
    GODOT_ERROR_RE = re.compile(r"(?im)^\s*(?:ERROR|SCRIPT ERROR|Parse Error):")
    # True = a missing Godot executable fails the check; False (default) = the
    # Godot check is skipped with a warning, so a project whose other languages
    # (e.g. Godot C#) are checked does not fail on a machine / image without Godot.
    REQUIRE_GODOT = False

    def __init__(self, bot, base_dir=".", godot="godot", timeout=120):
        """
        Inputs: bot (ChatSession); base_dir (str|Path) - the project folder;
        godot (str) - Godot 4 executable (name on PATH or a path); timeout (int,
        sec) - default limit for one Godot command.
        Output: None (configures the agent).
        """
        super().__init__(bot, base_dir=base_dir)
        self.base_dir = Path(self.base_dir).resolve()
        self.godot = godot
        self.timeout = timeout
        self.last_check = None

    def _binary(self):
        """Inputs: none. Output: str - the Godot executable's full path, else its name."""
        return shutil.which(self.godot) or self.godot

    def _run(self, args, root: Path | None = None, timeout=None):
        """
        Inputs: args (list[str]) - Godot arguments after --headless --path <root>;
        root (Path|None) - the project folder (None = base_dir); timeout (int|None,
        sec; None = self.timeout).
        Output: (returncode, stdout, stderr). 127 when Godot is not found, 124 on a
        timeout (stderr then ends with "Godot command timed out.").
        """
        root = Path(root or self.base_dir)
        command = [
            self._binary(),
            "--headless",
            "--path",
            str(root),
            *list(args),
        ]
        try:
            proc = subprocess.run(
                command,
                cwd=root,
                capture_output=True,
                text=True,
                timeout=timeout or self.timeout,
                env={**os.environ, "GODOT_SILENCE_ROOT_WARNING": "1"},
            )
        except FileNotFoundError:
            return 127, "", (
                f"Godot executable {self.godot!r} was not found. "
                "Install Godot 4 and ensure its executable is on PATH."
            )
        except subprocess.TimeoutExpired as exc:
            stdout = exc.stdout or ""
            stderr = exc.stderr or ""
            if isinstance(stdout, bytes):
                stdout = stdout.decode(errors="replace")
            if isinstance(stderr, bytes):
                stderr = stderr.decode(errors="replace")
            return 124, stdout, stderr + "\nGodot command timed out."

        return proc.returncode, proc.stdout or "", proc.stderr or ""

    def _godot_available(self, root: Path) -> bool:
        """
        Inputs: root (Path) - the project folder.
        Output: bool - `godot --version` runs (where the check runs: on this
        machine, or in the Docker image when the run uses Docker).
        """
        code, out, err = self._run(["--version"], root, timeout=30)
        return code not in (126, 127) and "not found" not in (out + err).lower()

    def _project_config(self, root: Path | None = None):
        """Inputs: root (Path|None; None = base_dir). Output: str - project.godot, "" if none."""
        config_path = Path(root or self.base_dir) / "project.godot"
        try:
            return config_path.read_text(encoding="utf-8")
        except OSError:
            return ""

    def _main_scene(self, root: Path | None = None):
        """
        Inputs: root (Path|None; None = base_dir).
        Output: Path|None - the run/main_scene of project.godot, when it is a file
        inside the project.
        """
        project_root = Path(root or self.base_dir).resolve()
        match = self.MAIN_SCENE_RE.search(self._project_config(project_root))
        if not match:
            return None

        resource_path = match.group(1)
        if resource_path.startswith("res://"):
            resource_path = resource_path[6:]
        elif resource_path.startswith("user://"):
            return None

        scene_path = (project_root / resource_path).resolve()
        try:
            scene_path.relative_to(project_root)
        except ValueError:
            return None

        return scene_path if scene_path.is_file() else None

    def _find_entry(self, root: Path, target_path: Path | None = None,
                    tests: dict | None = None):
        """
        Inputs: root (Path) - the project folder; target_path (Path|None) and
        tests (dict|None) - as PipelineAgent._find_entry (unused).
        Output: Path|None - what to check: the main scene, else project.godot,
        else the first .gd script (outside SKIP_DIRS).
        """
        root = Path(root).resolve()
        main_scene = self._main_scene(root)
        if main_scene is not None:
            return main_scene

        project_file = root / "project.godot"
        if project_file.is_file():
            return project_file

        scripts = sorted(
            path
            for path in root.rglob("*.gd")
            if not any(
                part in self.SKIP_DIRS
                for part in path.relative_to(root).parts
            )
        )
        return scripts[0] if scripts else None

    def _execute(self, entry: Path, root: Path, timeout: int):
        """
        Inputs: entry (Path) - from _find_entry; root (Path); timeout (int, sec).
        Output: (ok, stdout_lines, error_text) as PipelineAgent._execute: the
        project is opened headless in the editor (import + script parse), then
        its main scene, if it has one, runs for 2 frames. error_text is "" on
        success.
        """
        root = Path(root).resolve()
        if not (root / "project.godot").is_file():
            return False, [], (
                "No project.godot was found. Create a Godot project before "
                "running the project checks."
            )

        lines: list[str] = []
        runs = [(["--editor", "--quit"], "Godot editor check")]
        if self._main_scene(root) is not None:
            runs.append((["--quit-after", "2"], "Godot scene run"))
        for args, what in runs:
            code, stdout, stderr = self._run(args, root, timeout)
            output = (stdout + "\n" + stderr).strip()
            lines += [l.strip() for l in stdout.splitlines() if l.strip()]
            if code or self.GODOT_ERROR_RE.search(output):
                return False, lines, output or f"{what} exited with code {code}."
        return True, lines, ""

    def _execute_test(self, test_path: Path, root: Path, timeout: int):
        """
        Inputs: test_path (Path) - a .gd test script (extends SceneTree) inside
        the project; root (Path); timeout (int, sec).
        Output: (passed, output) as PipelineAgent._execute_test: passed on exit
        code 0 with no ERROR / SCRIPT ERROR / Parse Error line; output is "" on
        success, else what Godot printed.
        """
        root = Path(root).resolve()
        test_path = Path(test_path).resolve()
        try:
            relative_path = test_path.relative_to(root)
        except ValueError:
            return False, f"Test path is outside the project: {test_path}"

        resource_path = "res://" + relative_path.as_posix()
        code, stdout, stderr = self._run(
            ["--script", resource_path, "--quit-after", "2"], root, timeout
        )
        output = (stdout + "\n" + stderr).strip()

        if code:
            return False, output or f"Godot test exited with code {code}."
        if self.GODOT_ERROR_RE.search(output):
            return False, output
        return True, ""

    def _check_project(self, root: Path, target_path: Path | None,
                       tests: dict, timeout: int):
        """
        Inputs: as PipelineAgent._check_project.
        Output: (ok, error_text). When Godot cannot be run here: with
        REQUIRE_GODOT a failed check naming the missing executable, else (default)
        a passing check with a printed warning (the Godot part is skipped).
        Otherwise the shared check (_execute, then the test programs). Always
        leaves self.last_check as the dict the pipeline expects.
        """
        root = Path(root).resolve()
        if not self._godot_available(root):
            message = (
                f"Godot executable {self.godot!r} was not found. "
                "Install Godot 4 and add it to PATH"
                + (" (or to the project's Docker image)." if self.REQUIRE_GODOT else ".")
            )
            self.last_check = {"entry_failed": self.REQUIRE_GODOT,
                               "failed_ids": set(), "suite_failed": False}
            if self.REQUIRE_GODOT:
                return False, message
            print(f"[Godot] {message} Skipping the Godot check.")
            return True, ""

        return super()._check_project(root, target_path, tests, timeout)
