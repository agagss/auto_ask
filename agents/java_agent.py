import os
import re
import shutil
import subprocess
from pathlib import Path

from agents.pipeline_agent import PipelineAgent
from local.script_manager.java_script_helper import JavaTracebackHandler
from llm.protocols.java_protocol import JAVA_AGENT_PROMPT


class JavaAgent(PipelineAgent):
    """
    Java coding agent. One entry point:

        ok = await agent.run(task, target_filename, folder_name)

      folder_name     : project folder (created if missing); every file the LLM
                        creates/changes is relative to it.
      target_filename : optional file (relative to folder_name, or a full path)
                        whose full source is put in every prompt.

    Flow (see PipelineAgent._run_check_loop): prompt -> apply -> compile + run
    the entry -> run every `### Test case:` test program -> on failure send
    state + error back -> retry, up to bot.max_retries times.

    Build:
      * pom.xml present: `mvn -q -B compile`, classes in target/classes
      * otherwise: `javac -d out <every .java file>`, classes in out/
    Run: `java -cp <classes> <package.Class>` for the entry found by _find_entry.
    Tests: `java -ea -cp <classes>[:<maven deps>] <test file>.java` (single-file
    source mode, JDK 11+) from <folder>/.autotest/; passed on exit code 0.
    """

    AGENT_PROMPT = JAVA_AGENT_PROMPT
    PROJECT_EXTS = (".java", ".xml")
    OUTLINE_EXTS = (".java",)
    TEST_SUFFIX = ".java"
    SKIP_DIRS = PipelineAgent.SKIP_DIRS | {"out", "target", "build", ".gradle", ".mvn"}
    NO_ENTRY_MESSAGE = ("No .java file with `public static void main` was found in the "
                        "target folder. Create a class with a main method, or send a "
                        "### Test case window.")

    MAIN_RE = re.compile(r"static\s+void\s+main\s*\(")
    PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.MULTILINE)
    ENTRY_NAMES = ("Main.java", "App.java", "Program.java")

    def __init__(self, bot, base_dir: str | Path = ".", java: str = "java",
                 javac: str = "javac", mvn: str = "mvn"):
        """
        Inputs: bot (ChatSession); base_dir (str|Path) - root written paths stay inside;
        java, javac, mvn (str) - executables.
        Output: None.
        """
        super().__init__(bot, base_dir)
        self.java = java
        self.javac = javac
        self.mvn = mvn

    # ------------------------------------------------------------------
    # Build / run
    # ------------------------------------------------------------------
    # What never returns in Java (timeout reports, PipelineAgent._timeout_report).
    BLOCKING_HINT = ("a GUI (Swing / JavaFX / AWT: the event thread keeps the JVM alive), "
                     "Scanner / BufferedReader in a loop (hasNextLine() is false / readLine() "
                     "returns null when input ends - stop then), a ServerSocket or HTTP "
                     "server, non-daemon threads or an ExecutorService never shut down, "
                     "Thread.sleep loops,")
    TIMEOUT_HINTS = {**PipelineAgent.TIMEOUT_HINTS, "build": (
        "The build did not finish. Usual causes: Maven is downloading dependencies or "
        "plugins (slow or no network, an unreachable repository), or a very large "
        "project. A build never waits for input.")}

    def _sh(self, cmd: list[str], cwd: Path, timeout: int,
            what: str = "build") -> tuple[int, str, str]:
        """
        Inputs: cmd (list[str]); cwd (Path); timeout (int, sec); what (str) -
        "build", "entry" or "test", for a timeout report.
        Output: (returncode, stdout, stderr). A missing executable gives -1 with an
        explanatory stderr; a timeout gives -1, the stdout so far and as stderr the
        full timeout report (_timeout_report: step, command, usual causes, the end
        of both streams).
        """
        try:
            proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
            return proc.returncode, proc.stdout, proc.stderr
        except FileNotFoundError:
            return -1, "", f"`{cmd[0]}` not found; install a JDK (and Maven for pom.xml projects)."
        except subprocess.TimeoutExpired as e:
            out, err = self._timeout_output(e)
            return -1, out, self._timeout_report(cmd, cwd, cwd, what, timeout, out, err)

    def _sources(self, root: Path) -> list[Path]:
        """
        Inputs: root (Path).
        Output: list[Path] - every .java file of the project (never the test
        folder, which is in SKIP_DIRS).
        """
        return [f for f in self.project_files(root) if f.suffix.lower() == ".java"]

    def _build(self, root: Path, timeout: int) -> tuple[bool, Path | None, str]:
        """
        Inputs: root (Path) - project folder; timeout (int, sec).
        Output: (ok, classes_dir, error_text). The out/ folder is recreated on
        every build so deleted classes never linger.
        """
        if (root / "pom.xml").exists():
            rc, out, err = self._sh([self.mvn, "-q", "-B", "compile"], root, timeout)
            if rc == -1:                 # missing Maven, or the timeout report
                return False, root / "target" / "classes", err
            return rc == 0, root / "target" / "classes", (out + "\n" + err).strip()[-3000:]

        sources = self._sources(root)
        if not sources:
            return False, None, "No .java files in the target folder."
        outdir = root / "out"
        shutil.rmtree(outdir, ignore_errors=True)
        outdir.mkdir(parents=True, exist_ok=True)
        rc, out, err = self._sh(
            [self.javac, "-encoding", "UTF-8", "-d", str(outdir), *map(str, sources)],
            root, timeout)
        if rc == -1:                     # missing javac, or the timeout report
            return False, outdir, err
        return rc == 0, outdir, (out + "\n" + err).strip()[-3000:]

    def _maven_classpath(self, root: Path, timeout: int) -> list[str]:
        """
        Inputs: root (Path) - a Maven project folder; timeout (int, sec).
        Output: list[str] - the dependency jars from
        `mvn dependency:build-classpath` ([] if Maven cannot tell).
        """
        out_file = self._test_dir(root) / "maven-classpath.txt"
        out_file.parent.mkdir(parents=True, exist_ok=True)
        rc, _, _ = self._sh([self.mvn, "-q", "-B", "dependency:build-classpath",
                             f"-Dmdep.outputFile={out_file}"], root, timeout)
        if rc != 0 or not out_file.exists():
            return []
        text = out_file.read_text(encoding="utf-8", errors="replace").strip()
        return [p for p in text.split(os.pathsep) if p]

    def _main_class(self, entry: Path) -> str:
        """
        Inputs: entry (Path) - a .java file.
        Output: str - fully qualified class name: its package (if any) + file name.
        """
        text = entry.read_text(encoding="utf-8", errors="replace")
        m = self.PACKAGE_RE.search(text)
        return f"{m.group(1)}.{entry.stem}" if m else entry.stem

    def _has_main(self, path: Path) -> bool:
        """Inputs: path (Path). Output: bool - the file declares a main method."""
        return bool(self.MAIN_RE.search(path.read_text(encoding="utf-8", errors="replace")))

    def _find_entry(self, root: Path, target_path: Path | None,
                    tests: dict[str, list[dict]]) -> Path | None:
        """
        Inputs: root (Path); target_path (Path|None); tests (dict) - unused.
        Output: Path|None - the class file to run, first match of:
          1. target_path, if it is a .java file with a main method
          2. a .java file with a main method (Main/App/Program preferred)
        """
        if (target_path and target_path.exists() and target_path.suffix.lower() == ".java"
                and self._has_main(target_path)):
            return target_path

        mains = [f for f in self._sources(root) if self._has_main(f)]
        mains.sort(key=lambda p: (p.name not in self.ENTRY_NAMES,
                                  len(p.relative_to(root).parts), str(p)))
        return mains[0] if mains else None

    def _format_java_error(self, source: Path, root: Path, err: str) -> str:
        """
        Inputs: source (Path) - the .java file that was run; root (Path);
        err (str) - stderr of `java`.
        Output: str - stack trace formatted by JavaTracebackHandler, with the
        raw stderr tail added when no frame was found.
        """
        handler = JavaTracebackHandler(executable=str(source), project_root=root,
                                       stop_at_imported=True)
        formatted = handler.format(err or "(no output)")
        first = next((l.strip() for l in err.splitlines() if l.strip()), "")
        if "unknown Java runtime error" in formatted and first:
            formatted = formatted.replace("RuntimeError: unknown Java runtime error", first, 1)
        if "at " not in formatted:
            formatted += "\n\n" + (err or "(no output)")[-1500:]
        return formatted

    def _execute(self, entry: Path, root: Path, timeout: int):
        """
        Inputs: entry (Path) - the .java file whose class to run; root (Path);
        timeout (int, sec).
        Output: (ok, stdout_lines, error_text). ok is False on a compile error,
        a non-zero exit or a timeout; error_text is "" on success, the javac /
        maven output for build errors, a formatted stack trace for runtime errors.
        """
        ok, classes, error_text = self._build(root, timeout)
        if not ok:
            return False, [], error_text or "build failed"

        rc, out, err = self._sh(
            [self.java, "-cp", str(classes), self._main_class(entry)], root, timeout,
            what="entry")
        actual = [l.strip() for l in out.splitlines() if l.strip()]

        if rc == 0:
            return True, actual, ""
        if rc == -1:
            return False, actual, err
        return False, actual, self._format_java_error(entry, root, err)

    def _execute_test(self, test_path: Path, root: Path, timeout: int) -> tuple[bool, str]:
        """
        Inputs: test_path (Path) - test program in <root>/.autotest/; root (Path);
        timeout (int, sec).
        Output: (passed, output). Builds the project, then runs the test in
        single-file source mode with -ea and the project classes (plus Maven
        dependencies) on the classpath; passed on exit code 0. output is the
        build output, or the test's own stdout plus the stack trace.
        """
        ok, classes, error_text = self._build(root, timeout)
        if not ok:
            return False, error_text or "build failed"

        classpath = [str(classes)]
        if (root / "pom.xml").exists():
            classpath += self._maven_classpath(root, timeout)

        rc, out, err = self._sh(
            [self.java, "-ea", "-cp", os.pathsep.join(classpath), str(test_path)],
            root, timeout, what="test")
        if rc == 0:
            return True, ""
        if rc == -1:                     # missing java, or the timeout report (has the output)
            return False, err

        printed = "\n".join(l for l in out.splitlines() if l.strip())[-1500:]
        head = f"test output:\n{printed}\n\n" if printed else ""
        return False, head + self._format_java_error(test_path, root, err)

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
        Output: bool - True when the project compiles, runs cleanly and every
        test program passes.
        """
        root, rel_file = self.split_target(target_filename, folder_name)
        self.base_dir = root
        root.mkdir(parents=True, exist_ok=True)
        target_path = self._resolve(rel_file, root) if rel_file else None

        return await self._run_check_loop(
            task=task, root=root, target_path=target_path,
            max_extra_rounds=max_rounds, extra_prompt=extra_prompt,
            include_source=include_source, include_cascade=include_cascade,
            timeout=timeout, del_chat_after_finish=del_chat_after_finish,
            resume_url=resume_url,
        )
