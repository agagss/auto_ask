import json
import re
import subprocess
from pathlib import Path

from agents.pipeline_agent import PipelineAgent
from local.script_manager.js_script_helper import JSTracebackHandler
from llm.protocols.js_protocol import JS_AGENT_PROMPT

# Used if `node` cannot report its own list.
_FALLBACK_BUILTINS = {
    "assert", "buffer", "child_process", "cluster", "crypto", "dns", "events", "fs",
    "http", "http2", "https", "net", "os", "path", "perf_hooks", "process",
    "querystring", "readline", "stream", "string_decoder", "timers", "tty", "url",
    "util", "v8", "vm", "worker_threads", "zlib", "test",
}

PKG_NAME_RE = re.compile(r"^(?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*$")
REQUIRE_RE = re.compile(r"""require\(\s*['"]([^'"]+)['"]\s*\)""")
IMPORT_RE = re.compile(
    r"""(?:^|[\s;])(?:import|export)\s[^'"]*?from\s*['"]([^'"]+)['"]"""
    r"""|^\s*import\s*['"]([^'"]+)['"]"""
    r"""|\bimport\(\s*['"]([^'"]+)['"]\s*\)""",
    re.MULTILINE,
)
MISSING_RE = re.compile(r"Cannot find (?:module|package) '([^']+)'")


class JsAgent(PipelineAgent):
    """
    JavaScript (Node.js) coding agent. One entry point:

        ok = await agent.run(task, target_filename, folder_name)

      folder_name     : project folder (created if missing); every file the LLM
                        creates/changes is relative to it. npm packages are
                        installed into <folder>/node_modules.
      target_filename : optional file (relative to folder_name, or a full path)
                        whose full source is put in every prompt.

    Flow (see PipelineAgent._run_check_loop): prompt -> apply -> run the entry
    with node -> run every `### Test case:` test program -> on failure send
    state + stack trace back -> retry, up to bot.max_retries times. The script
    that is run is found by _find_entry.

    Test programs live in <folder>/.autotest/ (same extension as the file under
    test), reach project files with '../<path>', run with the project folder as
    working directory and pass on exit code 0.
    """

    AGENT_PROMPT = JS_AGENT_PROMPT
    PROJECT_EXTS = (".js", ".mjs", ".cjs")
    OUTLINE_EXTS = (".js", ".mjs", ".cjs", ".jsx")
    SKIP_DIRS = PipelineAgent.SKIP_DIRS | {"dist", "build", "coverage", ".cache"}

    MAIN_GUARD_RE = re.compile(r"require\.main\s*===\s*module")
    ENTRY_NAMES = ("main.js", "index.js", "app.js", "main.mjs", "index.mjs", "app.mjs")

    def __init__(
        self,
        bot,
        base_dir: str | Path = ".",
        node: str = "node",
        npm: str = "npm",
        use_npm: bool = True,
        npm_allowlist: set[str] | None = None,
        npm_timeout: int = 600,
    ):
        """
        Inputs: bot (ChatSession); base_dir (str|Path) - root written paths stay inside;
        node, npm (str) - executables; use_npm (bool) - install detected
        third-party packages into <folder>/node_modules; npm_allowlist
        (set[str]|None) - if given, only these package names may be installed;
        npm_timeout (int, sec) - cap per npm call.
        Output: None.
        """
        super().__init__(bot, base_dir)
        self.node = node
        self.npm = npm
        self.use_npm = use_npm
        self.npm_allowlist = {a.lower() for a in npm_allowlist} if npm_allowlist else None
        self.npm_timeout = npm_timeout
        self._builtins: set[str] | None = None
        self._installed: dict[Path, set[str]] = {}
        self._failed: dict[Path, set[str]] = {}
        self._manifest_seen: dict[Path, float] = {}

    # ------------------------------------------------------------------
    # npm packages
    # ------------------------------------------------------------------
    def _builtin_modules(self) -> set[str]:
        """
        Inputs: none.
        Output: set[str] - Node's built-in module names (asked from node once,
        a fixed list if node cannot be run).
        """
        if self._builtins is None:
            try:
                out = subprocess.run(
                    [self.node, "-p", "JSON.stringify(require('module').builtinModules)"],
                    capture_output=True, text=True, timeout=30,
                )
                self._builtins = set(json.loads(out.stdout))
            except (OSError, subprocess.TimeoutExpired, ValueError):
                self._builtins = set(_FALLBACK_BUILTINS)
        return self._builtins

    def _package_of(self, spec: str) -> str | None:
        """
        Inputs: spec (str) - a require/import specifier.
        Output: str|None - the npm package name ("lodash/fp" -> "lodash",
        "@a/b/c" -> "@a/b"); None for relative paths, node: / # specifiers
        and built-in modules.
        """
        if not spec or spec[0] in ".#/" or spec.startswith("node:"):
            return None
        builtins = self._builtin_modules()
        parts = spec.split("/")
        if spec in builtins or parts[0] in builtins:
            return None
        return "/".join(parts[:2]) if spec.startswith("@") else parts[0]

    def _detect_packages(self, paths: list[Path]) -> set[str]:
        """
        Inputs: paths (list[Path]) - JavaScript files to scan.
        Output: set[str] - third-party package names they require/import.
        Unreadable files are skipped.
        """
        found: set[str] = set()
        for path in paths:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            specs = REQUIRE_RE.findall(text)
            for groups in IMPORT_RE.findall(text):
                specs.extend(g for g in groups if g)
            for spec in specs:
                pkg = self._package_of(spec)
                if pkg:
                    found.add(pkg)
        return found

    def _npm(self, args: list[str], root: Path) -> subprocess.CompletedProcess:
        """
        Inputs: args (list[str]) - arguments after `npm`; root (Path) - cwd.
        Output: CompletedProcess - captured result.
        """
        return subprocess.run(
            [self.npm, *args, "--no-audit", "--no-fund"],
            cwd=root, capture_output=True, text=True, timeout=self.npm_timeout,
        )

    def _install_packages(self, root: Path, names: set[str]) -> set[str]:
        """
        Inputs: root (Path) - project folder; names (set[str]) - packages wanted.
        Output: set[str] - names that could NOT be installed (invalid name, not
        allowlisted, or npm failed). Already-present ones are skipped. Creates a
        minimal package.json if there is none. One batch first, then one by one.
        """
        done = self._installed.setdefault(root, set())
        failed = self._failed.setdefault(root, set())
        bad: set[str] = set()
        todo: set[str] = set()

        for n in names - done:
            if (root / "node_modules" / n).exists():
                done.add(n)
            elif n in failed or not PKG_NAME_RE.match(n):
                bad.add(n)
            elif self.npm_allowlist is not None and n.lower() not in self.npm_allowlist:
                print(f"[npm] '{n}' is not in the allowlist; skipping.")
                bad.add(n)
            else:
                todo.add(n)
        if not todo:
            return bad

        manifest = root / "package.json"
        if not manifest.exists():
            manifest.write_text(json.dumps(
                {"name": "project", "version": "1.0.0", "private": True}, indent=2),
                encoding="utf-8")

        print(f"[npm] Installing: {', '.join(sorted(todo))}")
        try:
            if self._npm(["install", *sorted(todo)], root).returncode == 0:
                done |= todo
                return bad
            for n in sorted(todo):
                res = self._npm(["install", n], root)
                if res.returncode == 0:
                    done.add(n)
                else:
                    print(f"[npm] Could not install '{n}': {res.stderr.strip()[-200:]}")
                    failed.add(n)
                    bad.add(n)
        except FileNotFoundError:
            print(f"[npm] `{self.npm}` not found; install Node.js/npm.")
            failed |= todo - done
            bad |= todo - done
        except subprocess.TimeoutExpired:
            print(f"[npm] npm timed out after {self.npm_timeout}s")
            failed |= todo - done
            bad |= todo - done
        return bad

    def _install_manifest(self, root: Path) -> None:
        """
        Inputs: root (Path) - project folder.
        Output: None. If package.json lists dependencies and node_modules is
        missing (or package.json changed since the last install), runs a plain
        `npm install` so the LLM's own manifest is honoured.
        """
        manifest = root / "package.json"
        if not manifest.exists():
            return
        mtime = manifest.stat().st_mtime
        if self._manifest_seen.get(root) == mtime:
            return
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not (data.get("dependencies") or data.get("devDependencies")):
            return
        print("[npm] Installing from package.json ...")
        try:
            self._npm(["install"], root)
        except (OSError, subprocess.TimeoutExpired) as e:
            print(f"[npm] npm install failed: {e}")
        self._manifest_seen[root] = manifest.stat().st_mtime

    def _install_from_stderr(self, stderr: str, root: Path) -> bool:
        """
        Inputs: stderr (str) - output of a failed run; root (Path).
        Output: bool - True if a package named in a "Cannot find module" error
        was newly installed (so re-running is worthwhile). Catches requires
        static analysis missed (computed names, test-only packages).
        """
        names = {self._package_of(m) for m in MISSING_RE.findall(stderr)} - {None}
        names -= self._installed.get(root, set()) | self._failed.get(root, set())
        if not names:
            return False
        return len(self._install_packages(root, names)) < len(names)

    def _prepare(self, root: Path) -> None:
        """
        Inputs: root (Path).
        Output: None. With use_npm: installs package.json dependencies, then
        every third-party package found in the project's source files.
        """
        if not self.use_npm:
            return
        self._install_manifest(root)
        self._install_packages(root, self._detect_packages(self.project_files(root)))

    # ------------------------------------------------------------------
    # Run
    # ------------------------------------------------------------------
    def _package_main(self, root: Path) -> Path | None:
        """
        Inputs: root (Path).
        Output: Path|None - the "main" file named in <root>/package.json, if it exists.
        """
        try:
            data = json.loads((root / "package.json").read_text(encoding="utf-8"))
            main = data.get("main")
            return self._resolve(main, root) if main else None
        except (OSError, ValueError):
            return None

    def _find_entry(self, root: Path, target_path: Path | None,
                    tests: dict[str, list[dict]]) -> Path | None:
        """
        Inputs: root (Path); target_path (Path|None); tests (dict) - unused.
        Output: Path|None - the script to run, first match of:
          1. target_path, if it is a JavaScript file
          2. the "main" file of package.json
          3. a file with a `require.main === module` guard
             (main/index/app preferred)
          4. a file named main/index/app
        """
        if target_path and target_path.exists() and target_path.suffix.lower() in self.PROJECT_EXTS:
            return target_path

        main = self._package_main(root)
        if main and main.is_file():
            return main

        files = self.project_files(root)
        guarded = [f for f in files
                   if self.MAIN_GUARD_RE.search(f.read_text(encoding="utf-8", errors="replace"))]
        guarded.sort(key=lambda p: (p.name not in self.ENTRY_NAMES, str(p)))
        if guarded:
            return guarded[0]

        named = [f for f in files if f.name in self.ENTRY_NAMES]
        named.sort(key=lambda p: (len(p.relative_to(root).parts), str(p)))
        return named[0] if named else None

    # What never returns in Node (timeout reports, PipelineAgent._timeout_report).
    BLOCKING_HINT = ("a server (http.createServer().listen(), express app.listen()), "
                     "setInterval / setTimeout timers that are never cleared, a readline "
                     "interface or process.stdin that is never closed (stop on 'close' / "
                     "'end'), an open socket or database connection, an await on a Promise "
                     "that never settles,")

    def _run_script(self, path: Path, timeout: int,
                    cwd: Path | None = None, what: str = "entry",
                    root: Path | None = None) -> tuple[list[str], str, int]:
        """
        Inputs: path (Path) - script to run; timeout (int, sec); cwd (Path|None)
        - working directory (default: the script's folder); what (str) - "entry"
        or "test", for a timeout report; root (Path|None) - the project (paths in
        the report are shown relative to it).
        Output: (stdout lines, stderr, returncode). A missing node gives -1 with
        an explanatory stderr; a timeout gives -1, the lines printed so far and as
        stderr the full timeout report (_timeout_report).
        """
        cwd = cwd or path.parent
        arg = path.name if cwd == path.parent else str(path)
        cmd = [self.node, arg]
        try:
            proc = subprocess.run(
                cmd,
                cwd=cwd, capture_output=True, text=True, timeout=timeout,
            )
        except FileNotFoundError:
            return [], f"`{self.node}` not found; install Node.js.", -1
        except subprocess.TimeoutExpired as e:
            out, err = self._timeout_output(e)
            actual = [l.strip() for l in out.splitlines() if l.strip()]
            return actual, self._timeout_report(cmd, cwd, root, what, timeout, out, err), -1
        actual = [l.strip() for l in proc.stdout.splitlines() if l.strip()]
        return actual, proc.stderr.strip(), proc.returncode

    def _run_with_installs(self, path: Path, root: Path, timeout: int,
                           cwd: Path | None = None,
                           what: str = "entry") -> tuple[list[str], str, int]:
        """
        Inputs: path (Path); root (Path) - where packages are installed;
        timeout (int, sec); cwd (Path|None) - as _run_script.
        Output: as _run_script. After a failure, installs a package named in a
        "Cannot find module" error and re-runs, at most 3 times.
        """
        actual, stderr, returncode = self._run_script(path, timeout, cwd, what, root)
        for _ in range(3):
            if (
                returncode == 0
                or not self.use_npm
                or not self._install_from_stderr(stderr, root)
            ):
                break
            actual, stderr, returncode = self._run_script(path, timeout, cwd, what, root)
        return actual, stderr, returncode

    def _format_stack(self, script: Path, root: Path, stderr: str) -> str:
        """
        Inputs: script (Path) - the file that was run; root (Path); stderr (str).
        Output: str - stack trace formatted by JSTracebackHandler, plus the raw
        stderr tail when no frame was found (e.g. a SyntaxError).
        """
        handler = JSTracebackHandler(script=script, project_root=root,
                                     stop_at_imported=True, node=self.node)
        stderr = stderr or "(no output)"
        report = handler.report(stderr)
        if report and "Traceback" in report:
            return report
        return (report + "\n\n" if report else "") + stderr[-1500:]

    def _execute(self, entry: Path, root: Path, timeout: int):
        """
        Inputs: entry (Path) - the JavaScript file to run; root (Path); timeout (int, sec).
        Output: (ok, stdout_lines, error_text). ok is False on a non-zero exit
        or a timeout; error_text is "" on success and a formatted stack trace
        (plus the raw stderr tail when no frame was found, e.g. SyntaxError).
        """
        actual, stderr, returncode = self._run_with_installs(entry, root, timeout)

        if returncode == -1:
            return False, actual, stderr
        if returncode != 0:
            return False, actual, self._format_stack(entry, root, stderr)
        return True, actual, ""

    def _test_suffix(self, source: Path) -> str:
        """
        Inputs: source (Path) - the file under test.
        Output: str - its extension if it is .js/.mjs/.cjs (same module
        system), else ".js".
        """
        suffix = source.suffix.lower()
        return suffix if suffix in self.PROJECT_EXTS else ".js"

    def _execute_test(self, test_path: Path, root: Path, timeout: int) -> tuple[bool, str]:
        """
        Inputs: test_path (Path) - test program in <root>/.autotest/; root (Path);
        timeout (int, sec).
        Output: (passed, output). Runs it with node from root; passed on exit
        code 0. output holds the test's own stdout and the stack trace.
        """
        actual, stderr, returncode = self._run_with_installs(test_path, root, timeout,
                                                             cwd=root, what="test")
        if returncode == 0:
            return True, ""
        if returncode == -1:            # missing node, or the timeout report (has the output)
            return False, stderr

        printed = "\n".join(actual)[-1500:]
        head = f"test output:\n{printed}\n\n" if printed else ""
        return False, head + self._format_stack(test_path, root, stderr)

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
        Output: bool - True when the entry script runs cleanly and every test
        program passes.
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
