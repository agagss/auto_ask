import os
import re
import signal
import subprocess
from pathlib import Path

from agents.pipeline_agent import PipelineAgent
from local.script_manager.go_script_helper import GoTracebackHandler
from llm.protocols.go_protocol import GO_AGENT_PROMPT


class GoAgent(PipelineAgent):
    """
    Go coding agent. One entry point:

        ok = await agent.run(task, target_filename, folder_name)

      folder_name     : project folder = Go module root (created if missing);
                        every file the LLM creates/changes is relative to it.
                        Binaries go to <folder>/build.
      target_filename : optional file (relative to folder_name, or a full path)
                        whose full source is put in every prompt.

    Flow (see PipelineAgent._run_check_loop): prompt -> apply -> go build ./...
    -> build + run the entry -> go test every `### Test case:` test file -> on
    failure send state + error back -> retry, up to bot.max_retries times.

    Module: a missing go.mod is created with `go mod init <module>` (default
    "app") before the first build. When a source file imports a third-party
    module, `go mod tidy` is run (again only when that import set changes).
    Every prompt states the module path, so the LLM knows the import paths.

    Build / run:
        go build ./...                        every package must compile
        go build -o build/<entry> ./<dir>     the package main folder of the entry
        build/<entry>                         run from the project folder
    race=True adds -race (needs cgo); vet=True also runs `go vet ./...`.
    A panic is reported by GoTracebackHandler (project frames only).

    Tests: a test program is one `_test.go` file written to <folder>/.autotest/
    and run with `go test -count=1 -v <file>` (file mode: its own package,
    importing project packages by module path); passed on exit code 0 with
    at least one test run. Dot-folders are never part of ./..., so the test
    never affects the project's build.
    """

    AGENT_PROMPT = GO_AGENT_PROMPT
    PROJECT_EXTS = (".go", ".mod")
    OUTLINE_EXTS = (".go",)
    TEST_SUFFIX = "_test.go"
    SKIP_DIRS = PipelineAgent.SKIP_DIRS | {"build", "bin", "vendor", ".cache"}
    NO_ENTRY_MESSAGE = ("No Go file with `package main` and `func main()` was found in "
                        "the target folder. Create a main package, or send a "
                        "### Test case window.")

    PACKAGE_RE = re.compile(r"^package\s+(\w+)", re.MULTILINE)
    FUNC_MAIN_RE = re.compile(r"^func\s+main\s*\(\s*\)", re.MULTILINE)
    COMMENT_RE = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)
    MODULE_RE = re.compile(r"^module\s+(\S+)", re.MULTILINE)
    IMPORT_LINE_RE = re.compile(r'^import\s+(?:[\w.]+\s+)?"([^"]+)"', re.MULTILINE)
    IMPORT_BLOCK_RE = re.compile(r"^import\s*\((.*?)\)", re.MULTILINE | re.DOTALL)
    QUOTED_RE = re.compile(r'"([^"]+)"')
    TEST_NOISE_RE = re.compile(r"^(?:=== (?:RUN|PAUSE|CONT|NAME)|--- PASS|PASS$|ok\s)")
    ENTRY_NAMES = ("main.go",)
    BUILD_DIR = "build"
    MAX_ERROR_CHARS = 3000

    def __init__(
        self,
        bot,
        base_dir: str | Path = ".",
        go: str = "go",
        module: str = "app",
        race: bool = False,
        vet: bool = False,
        build_flags: list[str] | None = None,
        setup_timeout: int = 300,
    ):
        """
        Inputs: bot (ChatSession); base_dir (str|Path) - root written paths stay
        inside; go (str) - go executable; module (str) - module path used when
        go.mod has to be created; race (bool) - build and test with -race;
        vet (bool) - also run `go vet ./...`; build_flags (list[str]|None) -
        added to every go build / go test (e.g. ["-tags=integration"]);
        setup_timeout (int, sec) - for go mod init / go mod tidy.
        Output: None.
        """
        super().__init__(bot, base_dir)
        self.go = go
        self.module = module
        self.race = race
        self.vet = vet
        self.build_flags = list(build_flags) if build_flags else []
        self.setup_timeout = setup_timeout
        self._tidy_key: tuple | None = None    # import set + go.mod of the last tidy
        self._tidy_error = ""                  # its output when it failed

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _env() -> dict:
        """
        Inputs: none.
        Output: dict - the process environment with GOTOOLCHAIN=local unless
        it is already set, so a go.mod asking for a newer Go fails with a
        clear error instead of silently downloading a toolchain.
        """
        env = dict(os.environ)
        env.setdefault("GOTOOLCHAIN", "local")
        return env

    # What never returns in Go (timeout reports, PipelineAgent._timeout_report).
    BLOCKING_HINT = ("a server (http.ListenAndServe, a net.Listener Accept loop), "
                     "select {} or a receive from a channel nobody sends on, a "
                     "sync.WaitGroup that never reaches zero, a mutex deadlock, "
                     "bufio.Scanner on stdin without stopping when Scan() is false, "
                     "time.Sleep / ticker loops,")
    TIMEOUT_HINTS = {**PipelineAgent.TIMEOUT_HINTS, "build": (
        "The build did not finish. Usual causes: go is downloading modules (slow or no "
        "network, an unreachable GOPROXY), or a very large module. A build never waits "
        "for input.")}

    def _sh(self, cmd: list[str], cwd: Path, timeout: int,
            what: str | None = None) -> tuple[int | None, str, str]:
        """
        Inputs: cmd (list[str]); cwd (Path); timeout (int, sec); what (str|None) -
        "build", "entry" or "test", for a timeout report (None: "build" for a go
        command, "entry" for a program).
        Output: (returncode, stdout, stderr). A missing executable gives returncode
        None with an explanatory stderr; a timeout gives None, the stdout so far and
        as stderr the full timeout report (_timeout_report: step, command, usual
        causes, the end of both streams).
        """
        try:
            proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                                  timeout=timeout, errors="replace", env=self._env())
            return proc.returncode, proc.stdout, proc.stderr
        except FileNotFoundError:
            return None, "", f"`{cmd[0]}` not found; install Go (https://go.dev/dl/)."
        except subprocess.TimeoutExpired as e:
            step = what or ("build" if cmd[0] == self.go else "entry")
            out, err = self._timeout_output(e)
            return None, out, self._timeout_report(cmd, cwd, cwd, step, timeout, out, err)

    @classmethod
    def _code(cls, path: Path) -> str:
        """Inputs: path (Path) - a .go file. Output: str - its text without comments."""
        return cls.COMMENT_RE.sub("", path.read_text(encoding="utf-8", errors="replace"))

    def _has_main(self, path: Path) -> bool:
        """
        Inputs: path (Path).
        Output: bool - a non-test .go file of package main that defines func main().
        """
        if path.name.endswith("_test.go"):
            return False
        code = self._code(path)
        pkg = self.PACKAGE_RE.search(code)
        return bool(pkg and pkg.group(1) == "main" and self.FUNC_MAIN_RE.search(code))

    def _sources(self, root: Path) -> list[Path]:
        """
        Inputs: root (Path).
        Output: list[Path] - every .go file of the project (never the test
        folder, which is in SKIP_DIRS).
        """
        return [f for f in self.project_files(root) if f.suffix.lower() == ".go"]

    def _module_path(self, root: Path) -> str | None:
        """Inputs: root (Path). Output: str|None - the module path from go.mod."""
        gomod = root / "go.mod"
        if not gomod.is_file():
            return None
        m = self.MODULE_RE.search(gomod.read_text(encoding="utf-8", errors="replace"))
        return m.group(1).strip('"') if m else None

    def _imports(self, path: Path) -> set[str]:
        """Inputs: path (Path) - a .go file. Output: set[str] - its import paths."""
        code = self._code(path)
        found = set(self.IMPORT_LINE_RE.findall(code))
        for block in self.IMPORT_BLOCK_RE.findall(code):
            found.update(self.QUOTED_RE.findall(block))
        return found

    def _external_imports(self, root: Path) -> set[str]:
        """
        Inputs: root (Path).
        Output: set[str] - imports of third-party modules: the first path
        element has a dot (standard library paths never do) and the path is
        not inside this module.
        """
        module = self._module_path(root) or self.module
        out = set()
        for f in self._sources(root):
            for imp in self._imports(f):
                if imp == module or imp.startswith(module + "/"):
                    continue
                if "." in imp.split("/", 1)[0]:
                    out.add(imp)
        return out

    @staticmethod
    def _relativize(text: str, root: Path) -> str:
        """
        Inputs: text (str) - go tool / runtime output; root (Path).
        Output: str - text with absolute project paths shown relative to root.
        """
        prefix = str(root) + os.sep
        return text.replace(prefix, "").replace(prefix.replace("\\", "/"), "")

    @staticmethod
    def _exe_name(stem: str) -> str:
        """Inputs: stem (str). Output: str - binary file name (adds .exe on Windows)."""
        return f"{stem}.exe" if os.name == "nt" else stem

    def _flags(self) -> list[str]:
        """Inputs: none. Output: list[str] - flags for go build / go test."""
        return (["-race"] if self.race else []) + self.build_flags

    # ------------------------------------------------------------------
    # Module setup
    # ------------------------------------------------------------------
    def _prepare(self, root: Path) -> None:
        """
        Inputs: root (Path).
        Output: None. Creates <root>/build, runs `go mod init <module>` when
        go.mod is missing, and `go mod tidy` when the third-party imports (or
        go.mod) changed since the last tidy. A failing tidy is remembered in
        self._tidy_error and shown with the next build error.
        """
        (root / self.BUILD_DIR).mkdir(parents=True, exist_ok=True)

        if not (root / "go.mod").exists():
            print(f"[GoAgent] No go.mod; running `go mod init {self.module}`")
            rc, out, err = self._sh([self.go, "mod", "init", self.module], root,
                                    self.setup_timeout)
            if rc != 0:
                print(f"[GoAgent] go mod init failed: {(out + err).strip()}")

        external = self._external_imports(root)
        if not external:
            self._tidy_key, self._tidy_error = None, ""
            return
        gomod = root / "go.mod"
        key = (tuple(sorted(external)),
               gomod.read_text(encoding="utf-8", errors="replace") if gomod.exists() else "")
        if key == self._tidy_key:
            return

        print(f"[GoAgent] Third-party imports {sorted(external)}; running `go mod tidy`")
        rc, out, err = self._sh([self.go, "mod", "tidy"], root, self.setup_timeout)
        self._tidy_error = "" if rc == 0 else (
            "`go mod tidy` failed (third-party modules could not be added):\n"
            + self._relativize((out + "\n" + err).strip(), root)[-1500:])
        # keyed on go.mod AFTER tidy, so its own rewrite does not retrigger it
        self._tidy_key = (key[0], gomod.read_text(encoding="utf-8", errors="replace")
                          if gomod.exists() else "")

    def _with_tidy_error(self, text: str) -> str:
        """Inputs: text (str) - a build error. Output: str - plus the failed tidy output, if any."""
        return f"{text}\n\n{self._tidy_error}" if self._tidy_error else text

    # ------------------------------------------------------------------
    # Build / run
    # ------------------------------------------------------------------
    def _build_all(self, root: Path, timeout: int) -> tuple[bool, str]:
        """
        Inputs: root (Path); timeout (int, sec).
        Output: (ok, error_text) - `go build ./...` (and `go vet ./...` when
        vet is on), so every package compiles, not only those the entry or
        a test imports.
        """
        if not self._sources(root):
            return True, ""
        steps = [[self.go, "build", *self._flags(), "./..."]]
        if self.vet:
            steps.append([self.go, "vet", "./..."])
        for cmd in steps:
            rc, out, err = self._sh(cmd, root, timeout)
            if rc != 0:
                text = self._relativize((out + "\n" + err).strip(), root)
                return False, self._with_tidy_error(
                    (text or f"`{' '.join(cmd[1:])}` failed")[:self.MAX_ERROR_CHARS])
        return True, ""

    def _exe_path(self, entry: Path, root: Path) -> Path:
        """
        Inputs: entry (Path) - a file of the main package; root (Path).
        Output: Path - <root>/build/<name>, name = the package folder's name
        (the entry's stem for the root package).
        """
        stem = entry.parent.name if entry.parent != root else entry.stem
        return root / self.BUILD_DIR / self._exe_name(stem or "main")

    def _build(self, entry: Path, root: Path, timeout: int) -> tuple[bool, Path, str]:
        """
        Inputs: entry (Path) - a file of the main package to build; root (Path);
        timeout (int, sec).
        Output: (ok, exe_path, error_text). Builds the entry's whole folder (a
        Go package is a folder); the old binary is removed first.
        """
        exe = self._exe_path(entry, root)
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.unlink(missing_ok=True)

        rel_dir = entry.parent.relative_to(root).as_posix()
        pkg = "." if rel_dir == "." else f"./{rel_dir}"
        rc, out, err = self._sh([self.go, "build", *self._flags(), "-o", str(exe), pkg],
                                root, timeout)
        if rc != 0 or not exe.exists():
            text = self._relativize((out + "\n" + err).strip(), root)
            return False, exe, self._with_tidy_error((text or "build failed")[:self.MAX_ERROR_CHARS])
        return True, exe, ""

    def _format_runtime_error(self, returncode: int, stderr: str, root: Path) -> str:
        """
        Inputs: returncode (int) - non-zero exit code (negative = POSIX signal);
        stderr (str); root (Path).
        Output: str - for a panic / fatal error the GoTracebackHandler report
        (plus what was printed to stderr before it); for a data race the race
        report; otherwise "RuntimeError: ..." with the stderr tail.
        """
        stderr = stderr.strip()
        report = GoTracebackHandler(project_root=root, stop_at_imported=True).report(stderr)
        if report:
            cut = re.search(r"^(?:panic: |fatal error: )", stderr, re.MULTILINE)
            before = stderr[:cut.start()].strip() if cut else ""
            if before:
                report += "\n\nstderr before the crash:\n" + \
                          self._relativize(before, root)[-1000:]
            return report[:self.MAX_ERROR_CHARS]

        if "WARNING: DATA RACE" in stderr:
            head = "RuntimeError: data race detected (go -race)"
        elif returncode < 0:
            try:
                name = signal.Signals(-returncode).name
            except ValueError:
                name = f"signal {-returncode}"
            head = f"RuntimeError: process killed by {name}"
        else:
            head = f"RuntimeError: process exited with code {returncode}"
        tail = self._relativize(stderr, root)[-self.MAX_ERROR_CHARS:]
        return head + ("\n\n" + tail if tail else "")

    def _run_built(self, exe: Path, root: Path, timeout: int) -> tuple[bool, list[str], str]:
        """
        Inputs: exe (Path) - compiled binary; root (Path) - working directory
        and base for relative paths in messages; timeout (int, sec).
        Output: (ok, stdout_lines, error_text). ok is False on a non-zero
        exit, a panic, a data race or a timeout.
        """
        rc, out, err = self._sh([str(exe)], root, timeout)
        actual = [l.strip() for l in out.splitlines() if l.strip()]
        if rc is None:
            return False, actual, err
        if rc != 0:
            return False, actual, self._format_runtime_error(rc, err, root)
        if "WARNING: DATA RACE" in err:
            return False, actual, self._format_runtime_error(66, err, root)
        return True, actual, ""

    def _find_entry(self, root: Path, target_path: Path | None,
                    tests: dict[str, list[dict]]) -> Path | None:
        """
        Inputs: root (Path); target_path (Path|None); tests (dict) - unused.
        Output: Path|None - the file whose package to run, first match of:
          1. target_path, if it is a package main file with func main()
          2. such a file anywhere (main.go preferred, shallowest first)
        """
        if (target_path and target_path.exists() and target_path.suffix.lower() == ".go"
                and self._has_main(target_path)):
            return target_path

        mains = [f for f in self._sources(root) if self._has_main(f)]
        mains.sort(key=lambda p: (p.name not in self.ENTRY_NAMES,
                                  len(p.relative_to(root).parts), str(p)))
        return mains[0] if mains else None

    def _execute(self, entry: Path, root: Path, timeout: int):
        """
        Inputs: entry (Path) - a file of the main package; root (Path);
        timeout (int, sec).
        Output: (ok, stdout_lines, error_text). ok is False on a compile
        error, a non-zero exit, a panic or a timeout.
        """
        ok, exe, error_text = self._build(entry, root, timeout)
        if not ok:
            return False, [], error_text
        return self._run_built(exe, root, timeout)

    def _check_project(self, root: Path, target_path: Path | None,
                       tests: dict[str, list[dict]], timeout: int):
        """
        Inputs: as PipelineAgent._check_project.
        Output: (ok, error_text). First `go build ./...` (every package must
        compile, also in a library checked only by tests), then the shared
        check: every test program, then the Test files (_entries).
        """
        if self._entries(root, target_path, tests) or tests:
            self._prepare(root)
            print("\n[Pipeline] go build ./...")
            ok, error_text = self._build_all(root, timeout)
            if not ok:
                return False, error_text
        return super()._check_project(root, target_path, tests, timeout)

    # ------------------------------------------------------------------
    # Test programs
    # ------------------------------------------------------------------
    def _clean_test_output(self, text: str, root: Path) -> str:
        """
        Inputs: text (str) - go test output; root (Path).
        Output: str - relative paths, without the per-test RUN/PASS noise,
        with a panic's goroutine dump replaced by a GoTracebackHandler report.
        """
        cut = re.search(r"^(?:panic: |fatal error: )", text, re.MULTILINE)
        if cut:   # format on the absolute paths: they tell project and library frames apart
            report = GoTracebackHandler(project_root=root,
                                        stop_at_imported=True).report(text[cut.start():])
            if report:
                text = text[:cut.start()] + report
        text = self._relativize(text, root)
        lines = [l for l in text.splitlines() if not self.TEST_NOISE_RE.match(l.strip())]
        return "\n".join(lines).strip()

    def _execute_test(self, test_path: Path, root: Path, timeout: int) -> tuple[bool, str]:
        """
        Inputs: test_path (Path) - <root>/.autotest/test_<n>_<stem>_test.go;
        root (Path); timeout (int, sec).
        Output: (passed, output). `go test -count=1 -v <file>` from root;
        passed on exit code 0 when at least one test ran. output is the
        compile error, or the failing tests' messages (RUN/PASS lines removed).
        """
        rel = test_path.relative_to(root).as_posix()
        cmd = [self.go, "test", "-count=1", "-v", f"-timeout={timeout}s",
               *self._flags(), f"./{rel}"]
        rc, out, err = self._sh(cmd, root, timeout + 30, what="test")
        text = (out + "\n" + err).strip()

        if rc is None:
            return False, err
        if rc == 0:
            if "=== RUN" not in text or "no tests to run" in text:
                return False, ("the test program ran no test: it needs at least one "
                               "func TestXxx(t *testing.T) (Xxx starts with an upper-case "
                               "letter) in a file of package autotest")
            return True, ""
        cleaned = self._clean_test_output(text, root) or f"go test exited with code {rc}"
        return False, cleaned[-self.MAX_ERROR_CHARS:]

    # ------------------------------------------------------------------
    # Prompt context
    # ------------------------------------------------------------------
    def _folder_context(self, root: Path, target_path: Path | None,
                        include_source: bool, include_cascade: bool,
                        error_text: str = "") -> str:
        """
        Inputs: as PipelineAgent._folder_context.
        Output: str - the shared context plus a "### Go module" block giving
        the module path the imports must use (the default one when go.mod
        does not exist yet).
        """
        context = super()._folder_context(root, target_path, include_source,
                                          include_cascade, error_text)
        module = self._module_path(root)
        if module:
            note = (f"### Go module\nmodule {module} (from go.mod): import a project "
                    f"package as \"{module}/<folder>\"; the package in the project "
                    f"folder itself is \"{module}\".")
        else:
            note = (f"### Go module\nThere is no go.mod yet: it will be created as "
                    f"`module {self.module}` before the first build, so import project "
                    f"packages as \"{self.module}/<folder>\". Do not write go.mod or "
                    f"go.sum yourself.")
        return f"{context}\n\n{note}" if context else note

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
        folder_name (str|Path|None) - project folder / module root, created if
        missing (default: the target file's folder); max_rounds (int) - cap on
        consecutive extra-file requests; other inputs as in
        PipelineAgent._run_check_loop.
        Output: bool - True when every package compiles, the entry (if any)
        runs cleanly and every test program passes.
        """
        root, rel_file = self.split_target(target_filename, folder_name)
        self.base_dir = root                      # paths the LLM writes stay inside it
        root.mkdir(parents=True, exist_ok=True)
        target_path = self._resolve(rel_file, root) if rel_file else None
        self._tidy_key, self._tidy_error = None, ""

        return await self._run_check_loop(
            task=task, root=root, target_path=target_path,
            max_extra_rounds=max_rounds, extra_prompt=extra_prompt,
            include_source=include_source, include_cascade=include_cascade,
            timeout=timeout, del_chat_after_finish=del_chat_after_finish,
            resume_url=resume_url,
        )
