import os
import re
import signal
import subprocess
from pathlib import Path

from agents.pipeline_agent import PipelineAgent
from local.script_manager.cpp_script_helper import CppTracebackHandler
from llm.protocols.cpp_protocol import CPP_AGENT_PROMPT


class CppAgent(PipelineAgent):
    """
    C++ coding agent. One entry point:

        ok = await agent.run(task, target_filename, folder_name)

      folder_name     : project folder (created if missing); every file the LLM
                        creates/changes is relative to it. Binaries go to
                        <folder>/build.
      target_filename : optional file (relative to folder_name, or a full path)
                        whose full source is put in every prompt.

    Flow (see PipelineAgent._run_check_loop): prompt -> apply -> compile + run
    the entry -> compile + run every `### Test case:` test program -> on
    failure send state + error back -> retry, up to bot.max_retries times.

    Build (no CMake): a file with int main() is compiled with every other
    project source file that has no main:
        g++ -std=c++17 -g -O0 -Wall -I <root> -I <file dir> <sources> -o <binary>
    The old binary is removed first so a stale build is never run.
    sanitize=True adds -fsanitize=address,undefined (gcc/clang on Linux/macOS).
    A test program is built the same way from <root>/.autotest/ and passes on
    exit code 0.

    Crashes: the error sent back holds a traceback across the project's files
    (CppTracebackHandler), so the files it names are put in the next prompt:
      * a sanitizer report (sanitize=True) is read from stderr;
      * a crash without one (signal, uncaught exception, failed assert) is
        run once more under gdb (`debugger`, if on PATH) for its backtrace;
        for an uncaught exception that shows the frame that threw.
    Without either, the error is the exit status plus the stderr tail.
    """

    AGENT_PROMPT = CPP_AGENT_PROMPT
    SOURCE_EXTS = (".cpp", ".cc", ".cxx", ".c++")
    HEADER_EXTS = (".h", ".hh", ".hpp", ".hxx", ".h++")
    PROJECT_EXTS = SOURCE_EXTS + HEADER_EXTS
    OUTLINE_EXTS = SOURCE_EXTS + HEADER_EXTS
    TEST_SUFFIX = ".cpp"
    SKIP_DIRS = PipelineAgent.SKIP_DIRS | {"build", "out", "cmake-build-debug",
                                           "cmake-build-release", ".cache"}
    NO_ENTRY_MESSAGE = ("No C++ source file with `int main()` was found in the target "
                        "folder. Create a source file with a main function, or send "
                        "a ### Test case window.")

    MAIN_RE = re.compile(r"\bint\s+main\s*\(")
    COMMENT_RE = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)
    ENTRY_NAMES = ("main.cpp", "main.cc", "main.cxx")
    BUILD_DIR = "build"
    MAX_ERROR_CHARS = 3000

    # Where a crash report starts in stderr (what comes before it is the
    # program's own output, kept as "stderr before the crash").
    REPORT_START_RE = re.compile(
        r"^(?:={20,}|AddressSanitizer:DEADLYSIGNAL|==\d+==|.+?:\d+:\d+: runtime error: |"
        r"terminate called |pure virtual method called|.*Assertion [`'].+' failed\.)"
    )
    # Windows exit codes (NTSTATUS) of a crashed process.
    WINDOWS_CRASHES = {
        0xC0000005: "access violation: invalid memory access",
        0xC00000FD: "stack overflow",
        0xC0000094: "integer division by zero",
        0xC0000409: "stack buffer overrun or fast fail (abort)",
        0xC000001D: "illegal instruction",
    }

    def __init__(
        self,
        bot,
        base_dir: str | Path = ".",
        cxx: str = "g++",
        std: str = "c++17",
        extra_flags: list[str] | None = None,
        sanitize: bool = False,
        debugger: str | None = "gdb",
    ):
        """
        Inputs: bot (ChatSession); base_dir (str|Path) - root written paths stay inside;
        cxx (str) - compiler executable (g++, clang++ ...); std (str) - language
        standard passed as -std=<std>; extra_flags (list[str]|None) - appended to
        every compile command (e.g. ["-pthread"]); sanitize (bool) - build with
        -fsanitize=address,undefined; debugger (str|None) - gdb executable used
        to re-run a crashed program for its backtrace (None = never; skipped
        when it is not on PATH).
        Output: None.
        """
        super().__init__(bot, base_dir)
        self.cxx = cxx
        self.std = std
        self.extra_flags = list(extra_flags) if extra_flags else []
        self.sanitize = sanitize
        self.debugger = debugger

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    # What never returns in C++ (timeout reports, PipelineAgent._timeout_report).
    BLOCKING_HINT = ("std::getline / std::cin in a loop without stopping when the input "
                     "ends, a game / render loop (SDL, SFML, GLFW / OpenGL window), a server "
                     "socket, a std::thread that is never joined, a deadlock on a mutex or "
                     "condition_variable, sleep_for loops,")

    def _sh(self, cmd: list[str], cwd: Path, timeout: int,
            env: dict | None = None, what: str = "build",
            root: Path | None = None) -> tuple[int | None, str, str]:
        """
        Inputs: cmd (list[str]); cwd (Path); timeout (int, sec); env (dict|None)
        - environment (None = the current one); what (str) - "build", "entry" or
        "test", for a timeout report; root (Path|None) - the project (paths in
        the report are shown relative to it).
        Output: (returncode, stdout, stderr). A missing executable gives returncode
        None with an explanatory stderr; a timeout gives None, the stdout so far
        and as stderr the full timeout report (_timeout_report).
        """
        try:
            proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                                  timeout=timeout, errors="replace", env=env)
            return proc.returncode, proc.stdout, proc.stderr
        except FileNotFoundError:
            return None, "", f"`{cmd[0]}` not found; install a C++ compiler (g++ or clang++)."
        except subprocess.TimeoutExpired as e:
            out, err = self._timeout_output(e)
            return None, out, self._timeout_report(cmd, cwd, root or cwd, what, timeout,
                                                   out, err)

    @classmethod
    def _strip_comments(cls, text: str) -> str:
        """
        Inputs: text (str) - C++ source.
        Output: str - the source with // and /* */ comments removed.
        """
        return cls.COMMENT_RE.sub("", text)

    def _has_main(self, path: Path) -> bool:
        """Inputs: path (Path). Output: bool - the file defines int main()."""
        text = path.read_text(encoding="utf-8", errors="replace")
        return bool(self.MAIN_RE.search(self._strip_comments(text)))

    def _sources(self, root: Path) -> list[Path]:
        """
        Inputs: root (Path).
        Output: list[Path] - every C++ source file of the project (never the
        test folder, which is in SKIP_DIRS).
        """
        return [f for f in self.project_files(root) if f.suffix.lower() in self.SOURCE_EXTS]

    @staticmethod
    def _relativize(text: str, root: Path) -> str:
        """
        Inputs: text (str) - compiler / runtime output; root (Path).
        Output: str - text with absolute project paths shown relative to root.
        """
        prefix = str(root) + os.sep
        return text.replace(prefix, "").replace(prefix.replace("\\", "/"), "")

    @staticmethod
    def _exe_name(stem: str) -> str:
        """Inputs: stem (str). Output: str - binary file name (adds .exe on Windows)."""
        return f"{stem}.exe" if os.name == "nt" else stem

    def _exe_path(self, entry: Path, root: Path) -> Path:
        """
        Inputs: entry (Path) - the source file with main; root (Path).
        Output: Path - <root>/build/<entry stem>[.exe].
        """
        return root / self.BUILD_DIR / self._exe_name(entry.stem)

    def _run_env(self) -> dict | None:
        """
        Inputs: none.
        Output: dict|None - for a sanitizer build, the current environment
        with UBSAN_OPTIONS=print_stacktrace=1 (unless already set), so an
        undefined-behaviour report has a stack too; None otherwise.
        """
        if not self.sanitize:
            return None
        env = dict(os.environ)
        env.setdefault("UBSAN_OPTIONS", "print_stacktrace=1")
        return env

    # ------------------------------------------------------------------
    # Build / run
    # ------------------------------------------------------------------
    def _prepare(self, root: Path) -> None:
        """
        Inputs: root (Path).
        Output: None. Creates <root>/build for the compiled binaries.
        """
        (root / self.BUILD_DIR).mkdir(parents=True, exist_ok=True)

    def _build(self, entry: Path, root: Path, timeout: int,
               exe: Path | None = None) -> tuple[bool, Path, str]:
        """
        Inputs: entry (Path) - the source file with main; root (Path);
        timeout (int, sec); exe (Path|None) - binary to write (default:
        _exe_path(entry, root)).
        Output: (ok, exe_path, error_text). entry is linked with every project
        source file that has no main; the old binary is removed first.
        """
        exe = exe or self._exe_path(entry, root)
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.unlink(missing_ok=True)

        others = [s for s in self._sources(root)
                  if s.resolve() != entry.resolve() and not self._has_main(s)]
        flags = [f"-std={self.std}", "-g", "-O0", "-Wall"]
        if self.sanitize:
            flags += ["-fsanitize=address,undefined", "-fno-omit-frame-pointer"]
        cmd = [self.cxx, *flags, *self.extra_flags,
               "-I", str(root), "-I", str(entry.parent),
               str(entry), *map(str, others), "-o", str(exe)]

        rc, out, err = self._sh(cmd, root, timeout)
        if rc is None:                   # missing compiler, or the timeout report
            return False, exe, err
        text = self._relativize((out + "\n" + err).strip(), root)
        if rc != 0 or not exe.exists():
            return False, exe, (text or "build failed")[:self.MAX_ERROR_CHARS]
        return True, exe, ""

    @staticmethod
    def _signal_name(returncode: int) -> str:
        """
        Inputs: returncode (int).
        Output: str - "SIGSEGV" etc. for a negative (POSIX signal) code,
        "signal N" for an unknown signal, "" for a normal exit code.
        """
        if returncode >= 0:
            return ""
        try:
            return signal.Signals(-returncode).name
        except ValueError:
            return f"signal {-returncode}"

    def _exit_status(self, returncode: int) -> str:
        """
        Inputs: returncode (int) - non-zero exit code (negative = POSIX signal).
        Output: str - e.g. "process killed by SIGSEGV (segmentation fault:
        invalid memory access)" or "process exited with code 1".
        """
        if returncode < 0:
            name = self._signal_name(returncode)
            status = f"process killed by {name}"
            if name == "SIGSEGV":
                status += " (segmentation fault: invalid memory access)"
            elif name == "SIGABRT":
                status += " (abort: failed assert, uncaught exception or std::terminate)"
            return status
        crash = self.WINDOWS_CRASHES.get(returncode & 0xFFFFFFFF)
        if crash:
            return f"process crashed with code 0x{returncode & 0xFFFFFFFF:08X} ({crash})"
        return f"process exited with code {returncode}"

    def _crashed(self, returncode: int, stderr: str) -> bool:
        """
        Inputs: returncode (int); stderr (str).
        Output: bool - the process died of a signal / Windows crash code, or
        the C++ runtime terminated it (uncaught exception). An ordinary
        non-zero exit (a test's own failed check) is not a crash.
        """
        return (returncode < 0
                or (returncode & 0xFFFFFFFF) in self.WINDOWS_CRASHES
                or "terminate called" in stderr
                or "pure virtual method called" in stderr)

    @staticmethod
    def _has_sanitizer_report(stderr: str) -> bool:
        """Inputs: stderr (str). Output: bool - it holds an AddressSanitizer / UBSan / LeakSanitizer report."""
        return ("ERROR: AddressSanitizer" in stderr or "ERROR: LeakSanitizer" in stderr
                or "runtime error:" in stderr)

    def _traceback(self, exe: Path, cwd: Path, root: Path, timeout: int,
                   returncode: int, stderr: str) -> str | None:
        """
        Inputs: exe (Path) - the binary that failed; cwd (Path) - where it ran;
        root (Path); timeout (int, sec); returncode (int); stderr (str).
        Output: str|None - a CppTracebackHandler report (project frames only,
        paths relative to root): from the sanitizer report in stderr if there
        is one, else - for a crash - from running exe once more under gdb.
        None when there is no report (no crash, gdb not available or not
        allowed to trace, or the crash did not happen again).
        """
        handler = CppTracebackHandler(exe, project_root=root, stop_at_imported=True,
                                      gdb=self.debugger or "gdb")
        if self._has_sanitizer_report(stderr):
            return handler.report(stderr)
        if not (self.debugger and self._crashed(returncode, stderr)
                and handler.debugger_available()):
            return None
        print(f"[CppAgent] {exe.name} crashed; running it under {self.debugger} for a backtrace ...")
        raw = handler.capture_raw(cwd=cwd, timeout=timeout)
        return handler.report(raw) if raw else None

    def _stderr_before_report(self, stderr: str) -> str:
        """
        Inputs: stderr (str).
        Output: str - what the program printed to stderr before the crash
        report (sanitizer block, terminate / assert message) began.
        """
        lines = stderr.splitlines()
        cut = next((i for i, l in enumerate(lines) if self.REPORT_START_RE.match(l.strip())),
                   len(lines))
        return "\n".join(lines[:cut]).strip()

    def _format_runtime_error(self, returncode: int, stderr: str, root: Path,
                              report: str | None = None) -> str:
        """
        Inputs: returncode (int) - non-zero exit code (negative = POSIX signal);
        stderr (str); root (Path); report (str|None) - a traceback from
        _traceback().
        Output: str - with a report: the report (plus the exit status of a
        crash when the report does not name its signal) and the stderr
        printed before the crash; without one: "RuntimeError: <exit status>"
        plus the stderr tail.
        """
        status = self._exit_status(returncode)
        if report:
            first, _, rest = report.partition("\n")
            sig = self._signal_name(returncode)
            if self._crashed(returncode, "") and not (sig and sig in report):
                first += f"\n({status})"
            text = first + ("\n" + rest if rest else "")
            before = self._stderr_before_report(stderr)
            if before:
                text += "\n\nstderr before the crash:\n" + self._relativize(before, root)[-1000:]
            return text[:self.MAX_ERROR_CHARS]

        head = f"RuntimeError: {status}"
        tail = self._relativize(stderr.strip(), root)[-self.MAX_ERROR_CHARS:]
        return head + ("\n\n" + tail if tail else "")

    def _run_built(self, exe: Path, cwd: Path, root: Path,
                   timeout: int, what: str = "entry") -> tuple[bool, list[str], str]:
        """
        Inputs: exe (Path) - compiled binary; cwd (Path); root (Path) - for
        relative paths in messages; timeout (int, sec); what (str) - "entry" or
        "test", for a timeout report (error_text is then that whole report).
        Output: (ok, stdout_lines, error_text). ok is False on a non-zero
        exit, a crash, a sanitizer report or a timeout; for a crash or a
        sanitizer report error_text holds a traceback when one is available.
        """
        rc, out, err = self._sh([str(exe)], cwd, timeout, env=self._run_env(),
                                what=what, root=root)
        actual = [l.strip() for l in out.splitlines() if l.strip()]
        stderr = err.strip()

        if rc is None:
            return False, actual, stderr
        if rc != 0 or self._has_sanitizer_report(stderr):
            report = self._traceback(exe, cwd, root, timeout, rc, stderr)
            return False, actual, self._format_runtime_error(rc or 1, stderr, root, report)
        return True, actual, ""

    def _find_entry(self, root: Path, target_path: Path | None,
                    tests: dict[str, list[dict]]) -> Path | None:
        """
        Inputs: root (Path); target_path (Path|None); tests (dict) - unused.
        Output: Path|None - the source file to run, first match of:
          1. target_path, if it is a C++ source file with int main()
          2. a C++ source file with int main() (main.cpp preferred, shallowest first)
        """
        if (target_path and target_path.exists()
                and target_path.suffix.lower() in self.SOURCE_EXTS
                and self._has_main(target_path)):
            return target_path

        mains = [f for f in self._sources(root) if self._has_main(f)]
        mains.sort(key=lambda p: (p.name not in self.ENTRY_NAMES,
                                  len(p.relative_to(root).parts), str(p)))
        return mains[0] if mains else None

    def _execute(self, entry: Path, root: Path, timeout: int):
        """
        Inputs: entry (Path) - the source file to build and run; root (Path);
        timeout (int, sec).
        Output: (ok, stdout_lines, error_text). ok is False on a compile error,
        a non-zero exit, a crash, a sanitizer report or a timeout; error_text is
        "" on success, the compiler output for build errors, a formatted
        runtime error (with a traceback for crashes) otherwise.
        """
        ok, exe, error_text = self._build(entry, root, timeout)
        if not ok:
            return False, [], error_text
        return self._run_built(exe, entry.parent, root, timeout)

    def _execute_test(self, test_path: Path, root: Path, timeout: int) -> tuple[bool, str]:
        """
        Inputs: test_path (Path) - test program in <root>/.autotest/; root (Path);
        timeout (int, sec).
        Output: (passed, output). Builds it with every project source file that
        has no main (binary next to it), runs it from root; passed on exit
        code 0. output is the compiler output, or the test's own stdout plus
        the runtime error (with a traceback for crashes).
        """
        exe = test_path.parent / self._exe_name(test_path.stem)
        ok, exe, error_text = self._build(test_path, root, timeout, exe=exe)
        if not ok:
            return False, error_text

        ok, actual, error_text = self._run_built(exe, root, root, timeout, what="test")
        if ok:
            return True, ""
        if self._is_timeout(error_text):     # the report already holds its output
            return False, error_text
        printed = "\n".join(actual)[-1500:]
        return False, (f"test output:\n{printed}\n\n" if printed else "") + error_text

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
        Output: bool - True when the entry file compiles and runs cleanly and
        every test program passes.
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
