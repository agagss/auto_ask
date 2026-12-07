import os
import re
import subprocess
import sys
from pathlib import Path

from agents.pipeline_agent import PipelineAgent
from local.script_manager.python_script_helper import PythonTracebackHelper, VenvHelper
from llm.protocols.python_protocol import PYTHON_AGENT_PROMPT


class PythonAgent(PipelineAgent):
    """
    Python coding agent. One entry point:

        ok = await agent.run(task, target_filename, folder_name)

      folder_name     : project folder (created if missing); every file the LLM
                        creates/changes is relative to it. A private venv lives
                        in <folder>/.venv.
      target_filename : optional file (relative to folder_name, or a full path)
                        whose full source is put in every prompt.

    Flow (see PipelineAgent._run_check_loop): prompt -> apply -> run the entry
    script -> run every `### Test case:` test program and acceptance test ->
    run the project's own pytest suite (if it has test_*.py / *_test.py
    files) -> on failure send state + traceback back -> retry, up to
    bot.max_retries times.

    Scripts run with the project folder on PYTHONPATH, so absolute imports of
    project packages (from agents.x import Y) work from any subfolder. Test
    programs run from <folder>/.autotest/ with the project folder as working
    directory and pass on exit code 0.

    Run in Docker (bot.run_in_docker): no venv and no automatic installs. Every
    run uses the image's `python`, built from docker/python-version.txt and
    docker/requirements.txt (pytest is always in it); a missing module is
    reported with a note to add its package to docker/requirements.txt
    (PipelineAgent._run_check).
    """

    AGENT_PROMPT = PYTHON_AGENT_PROMPT
    PROJECT_EXTS = (".py",)
    OUTLINE_EXTS = (".py",)
    TEST_SUFFIX = ".py"
    SKIP_DIRS = PipelineAgent.SKIP_DIRS | {".venv", ".mypy_cache", ".pytest_cache"}

    MAIN_GUARD_RE = re.compile(r"""if\s+__name__\s*==\s*['"]__main__['"]""")
    PYTEST_FILE_RE = re.compile(r"^(test_.+|.+_test)\.py$")
    CONTAINER_PYTHON = "python"        # the interpreter inside the Docker image
    # Added under a traceback that was shortened (library frames or chained exceptions
    # left out); the LLM can then ask for the whole one (ReplyProtocol.NEED_TRACEBACK).
    FULL_TB_NOTE = ("(Shortened: only the project's frames are shown. Ask with "
                    "### I need: full traceback to get the whole one.)")

    def __init__(
        self,
        bot,
        base_dir: str | Path = ".",
        use_venv: bool = True,
        pip_allowlist: set[str] | None = None,
        docker_config: dict | None = None,
    ):
        """
        Inputs: bot (ChatSession); base_dir (str|Path) - root written paths stay inside;
        use_venv (bool) - run in a private venv and install detected imports;
        pip_allowlist (set[str]|None) - restrict automatic installs to these pip
        names; docker_config (dict|None) - when set, venv preparation is skipped.
        Output: None.
        """
        super().__init__(bot, base_dir)
        self.use_venv = use_venv
        self.pip_allowlist = pip_allowlist
        self.docker_config = dict(docker_config) if docker_config is not None else None
        self._envs: dict[Path, VenvHelper] = {}

    @property
    def _local_venv(self) -> bool:
        """
        Inputs: none.
        Output: bool - True when runs use the private venv on this machine (use_venv,
        no docker_config and no "Run in Docker").
        """
        return self.use_venv and self.docker_config is None and not self.docker_on

    def _env_for(self, root: Path) -> VenvHelper:
        """
        Inputs: root (Path) - resolved working folder.
        Output: VenvHelper - cached helper for <root>/.venv.
        """
        if root not in self._envs:
            self._envs[root] = VenvHelper(root / ".venv", root, allowlist=self.pip_allowlist)
        return self._envs[root]

    # ------------------------------------------------------------------
    # Run
    # ------------------------------------------------------------------
    def _prepare(self, root: Path) -> None:
        """
        Inputs: root (Path).
        Output: None. With the local venv (_local_venv), creates it and installs
        every third-party import found under root; in Docker the image already
        holds docker/requirements.txt, so nothing is done.
        """
        if self._local_venv:
            env = self._env_for(root)
            env.prepare([p for p in self.project_files(root)
                         if env.venv_dir not in p.parents])

    def _find_entry(self, root: Path, target_path: Path | None,
                    tests: dict[str, list[dict]]) -> Path | None:
        """
        Inputs: root (Path); target_path (Path|None); tests (dict) - unused.
        Output: Path|None - the script to run, first match of:
          1. target_path, if it is a .py file
          2. a .py file with an `if __name__ == "__main__":` block
             (main.py / __main__.py preferred)
        """
        if target_path and target_path.exists() and target_path.suffix.lower() == ".py":
            return target_path

        mains = [f for f in self.project_files(root)
                 if self.MAIN_GUARD_RE.search(f.read_text(encoding="utf-8", errors="replace"))]
        mains.sort(key=lambda p: (p.name not in ("main.py", "__main__.py"), str(p)))
        return mains[0] if mains else None

    def _python(self, root: Path) -> str:
        """
        Inputs: root (Path).
        Output: str - the interpreter: the image's `python` in Docker, the project
        venv's python with use_venv, else the current interpreter.
        """
        if self.docker_on:
            return self.CONTAINER_PYTHON
        return str(self._env_for(root).python if self.use_venv else sys.executable)

    def _env_vars(self, root: Path) -> dict[str, str]:
        """
        Inputs: root (Path).
        Output: dict - environment for a child process: the current one with
        root put first on PYTHONPATH (in Docker only PYTHONPATH is passed on).
        """
        pythonpath = os.pathsep.join(p for p in (str(root), os.environ.get("PYTHONPATH", "")) if p)
        return {**os.environ, "PYTHONPATH": pythonpath}

    # What never returns in Python (timeout reports, PipelineAgent._timeout_report).
    BLOCKING_HINT = ("a GUI (tkinter mainloop(), pygame / pyglet / arcade loops, "
                     "plt.show()), input() in a loop (it raises EOFError when input ends - "
                     "stop then), a server (Flask app.run(), http.server, asyncio "
                     "run_forever), time.sleep loops, threads that are never joined,")

    def _run_script(self, path: Path, root: Path, timeout: int,
                    cwd: Path | None = None,
                    what: str = "entry") -> tuple[list[str], str, int]:
        """
        Inputs: path (Path) - script to run; root (Path) - picks the venv and is
        put first on PYTHONPATH; timeout (int, sec); cwd (Path|None) - working
        directory (default: the script's folder); what (str) - "entry" or "test",
        for a timeout report.
        Output: (stdout lines, stderr, returncode). A timeout gives returncode -1,
        the lines printed so far and as stderr the full timeout report
        (_timeout_report: step, command, usual causes, the end of both streams).
        """
        cwd = cwd or path.parent
        arg = path.name if cwd == path.parent else str(path)
        cmd = [self._python(root), arg]
        try:
            proc = subprocess.run(
                cmd,
                cwd=cwd, capture_output=True, text=True, timeout=timeout,
                env=self._env_vars(root),
            )
        except subprocess.TimeoutExpired as e:
            out, err = self._timeout_output(e)
            actual = [l.strip() for l in out.splitlines() if l.strip()]
            return actual, self._timeout_report(cmd, cwd, root, what, timeout, out, err), -1
        actual = [l.strip() for l in proc.stdout.splitlines() if l.strip()]
        return actual, proc.stderr.strip(), proc.returncode

    def _format_traceback(self, script: Path, root: Path, stderr: str, label: str) -> str:
        """
        Inputs: script (Path) - the program that failed; root (Path) - the project
        folder (in Docker it is mounted at the same path, so the frames' paths match);
        stderr (str) - the program's raw error output; label (str) - what was run,
        named over the full copy.
        Output: str - the traceback for the LLM: its last traceback, only the frames in
        project files (PythonTracebackHelper, mode="truncated", stop_at_imported: paths
        relative to root, library frames hidden except the call the error happened in,
        the error line is always kept). When that leaves anything
        out, the raw output is kept in bot.full_tracebacks under label and FULL_TB_NOTE
        is added, so the LLM can ask for it ("### I need: full traceback").
        """
        handler = PythonTracebackHelper(executable=script, project_root=root,
                                        stop_at_imported=True, mode="truncated")
        short = handler.format(stderr)
        if short.strip() == stderr.strip():
            return short
        store = getattr(self.bot, "full_tracebacks", None)
        if isinstance(store, list):
            store.append({"label": label, "text": stderr})
        return short + "\n\n" + self.FULL_TB_NOTE

    def _run_with_installs(self, path: Path, root: Path, timeout: int,
                           cwd: Path | None = None,
                           what: str = "entry") -> tuple[list[str], str, int]:
        """
        Inputs: as _run_script.
        Output: as _run_script. After a failure, installs a module named in a
        ModuleNotFoundError (imports static analysis missed: importlib,
        __import__, test-only imports) and re-runs, at most 3 times - only with
        the local venv (in Docker the packages come from docker/requirements.txt).
        """
        actual, stderr, returncode = self._run_script(path, root, timeout, cwd, what)
        for _ in range(3):
            if (
                returncode == 0
                or not self._local_venv
                or not self._env_for(root).install_from_stderr(stderr)
            ):
                break
            actual, stderr, returncode = self._run_script(path, root, timeout, cwd, what)
        return actual, stderr, returncode

    def _execute(self, entry: Path, root: Path, timeout: int):
        """
        Inputs: entry (Path) - the .py file to run; root (Path); timeout (int, sec).
        Output: (ok, stdout_lines, error_text). ok is False on a non-zero exit,
        a traceback or a timeout; error_text is "" on success and is formatted
        by PythonTracebackHelper when it is a traceback.
        """
        actual, stderr, returncode = self._run_with_installs(entry, root, timeout)

        if returncode == -1:
            return False, actual, stderr
        if returncode != 0 or "Traceback (most recent call last)" in stderr:
            return False, actual, self._format_traceback(
                entry, root, stderr or "(no output)", self._rel(entry, root))
        return True, actual, ""

    def _execute_test(self, test_path: Path, root: Path, timeout: int) -> tuple[bool, str]:
        """
        Inputs: test_path (Path) - test program in <root>/.autotest/; root (Path);
        timeout (int, sec).
        Output: (passed, output). Runs it with root as working directory;
        passed on exit code 0. output holds the test's own stdout (its
        expected/got messages) and the formatted traceback.
        """
        actual, stderr, returncode = self._run_with_installs(test_path, root, timeout,
                                                             cwd=root, what="test")
        if returncode == 0:
            return True, ""
        if returncode == -1:            # the timeout report already holds its output
            return False, stderr

        printed = "\n".join(actual)[-1500:]
        head = f"test output:\n{printed}\n\n" if printed else ""
        return False, head + self._format_traceback(
            test_path, root, stderr or f"(exit code {returncode})",
            f"test program {self._rel(test_path, root)}")

    def _run_project_suite(self, root: Path, timeout: int) -> tuple[bool | None, str]:
        """
        Inputs: root (Path); timeout (int, sec) - cap for the whole suite.
        Output: (passed, output). Runs `python -m pytest -q -x` in root when
        the project has test_*.py / *_test.py files (pytest is installed into
        the venv first with the local venv; the Docker image always has it). With an
        Include list, pytest is given only the included test files; without one it
        finds the tests under root itself.
        passed is None - nothing to run - when there are no such files, pytest
        collects no tests, or pytest is not available (not installable / not
        allowlisted); output is the tail of pytest's report on failure.
        """
        files = [p for p in self.project_files(root) if self.PYTEST_FILE_RE.match(p.name)]
        if not files:
            return None, ""
        if self._local_venv:
            if self._env_for(root).install({"pytest"}):
                print("[Pipeline] pytest could not be installed; skipping the "
                      "project's test suite.")
                return None, ""

        print(f"\n[Pipeline] Running the project's test suite "
              f"({len(files)} file(s)) with pytest ...")
        # pytest finds the tests itself, so the Ignore list is passed on to it. It
        # knows nothing of the Include list: then the included test files are named,
        # or it would search the whole root (other projects lying in it too).
        only = ([self._rel(p, root) for p in files]
                if self.ignore_rules.include is not None else [])
        cmd = [self._python(root), "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider",
               *(f"--ignore={rel}" for rel in self._ignored_paths(root)), *only]
        try:
            proc = subprocess.run(
                cmd,
                cwd=root, capture_output=True, text=True, timeout=timeout,
                env=self._env_vars(root),
            )
        except subprocess.TimeoutExpired as e:
            return False, self._timeout_error(e, cmd, root, root, "suite", timeout)

        output = (proc.stdout + "\n" + proc.stderr).strip()
        if proc.returncode == 0:
            print("[Agent] PASS: project test suite")
            return True, ""
        if proc.returncode == 5:                     # no tests collected
            return None, ""
        if "No module named pytest" in output:
            print("[Pipeline] pytest is not available; skipping the project's test suite.")
            return None, ""
        print("[Agent] FAIL: project test suite")
        return False, output[-self.TEST_OUTPUT_CHARS:]

    # ------------------------------------------------------------------
    # The pipeline
    # ------------------------------------------------------------------
    async def run(
        self,
        task: str,
        target_filename: str | Path | None = None,
        folder_name: str | Path | None = None,
        max_rounds: int = 3,
        extra_prompt: str | None = None,
        include_source: bool = True,
        include_cascade: bool = True,
        timeout: int = 120,
        del_chat_after_finish: bool = False,
        resume_url: str | None = None,
    ) -> bool:
        """
        Inputs: task (str); target_filename (str|Path|None) - file whose source
        goes in every prompt (relative to folder_name, or a full path);
        folder_name (str|Path|None) - project folder, created if missing
        (default: the target file's folder); max_rounds (int) - cap on
        consecutive extra-file requests; other inputs as in PipelineAgent._run_check_loop.
        Output: bool - True when the entry script runs cleanly, every test
        program, acceptance test and the pytest suite pass, and every task
        checklist item is done.
        """
        root, rel_file = self.split_target(target_filename, folder_name)
        self.base_dir = root                      # paths the LLM writes stay inside it
        root.mkdir(parents=True, exist_ok=True)
        target_path = self._resolve(rel_file, root) if rel_file else None

        return await self._run_check_loop(
            task=task, root=root, target_path=target_path,
            max_extra_rounds=max_rounds, extra_prompt=extra_prompt,
            include_source=include_source, include_cascade=include_cascade,
            timeout=timeout, del_chat_after_finish=del_chat_after_finish,
            resume_url=resume_url,
        )
