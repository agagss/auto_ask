from .treesitter_script_helper import TreeSitterScriptHelper
from .traceback_helper import Frame, TraceReport, TracebackHelper
import os
import re
import shutil


class CScriptHelper(TreeSitterScriptHelper):
    """
    C via tree-sitter-c: functions and struct/union/enum definitions
    (typedef'd ones are named after the typedef). Code inside #if/#ifdef
    blocks is still level-1. CppScriptHelper builds on this class.

    Note: ".h" is registered for C++ (a C++ parser reads C headers fine).
    """

    language = "c"
    extensions = (".c",)

    grammar_module = "tree_sitter_c"
    pip_name = "tree-sitter-c"

    wrapper_types = ("declaration", "type_definition")
    transparent_types = (
        "preproc_if", "preproc_ifdef", "preproc_else",
        "preproc_elif", "preproc_elifdef",
    )
    semicolon_after = ("struct_specifier", "union_specifier", "enum_specifier")

    # node type -> kind, for definitions that have a body
    class_types = {
        "struct_specifier": "struct",
        "union_specifier": "union",
        "enum_specifier": "enum",
    }

    _NAME_TYPES = {
        "identifier", "field_identifier", "qualified_identifier",
        "destructor_name", "operator_name", "type_identifier",
        "template_function", "template_method",
    }

    def _declarator_name(self, node, src) -> str:
        """
        Inputs: node (Node) - a declarator (pointer/function/array/...
        declarator chain) or None; src (bytes).
        Output: str - the declared identifier (may be qualified, e.g.
        "Foo::bar", or "operator=="), "" if not found.
        """
        for _ in range(32):
            if node is None:
                return ""
            if node.type in self._NAME_TYPES:
                return self._text(src, node)

            inner = node.child_by_field_name("declarator")
            if inner is None:
                named = [c for c in node.children if c.is_named]
                inner = named[0] if named else None
            node = inner

        return ""

    def _describe(self, node, src):
        """
        Inputs: node (Node); src (bytes).
        Output: ("function", name[, parent]) for function definitions
        (`A::b` becomes name "b" with parent "A"), (kind, name) for
        struct/union/enum (and C++ class) definitions, else None.
        """
        t = node.type

        if t == "function_definition":
            name = self._declarator_name(
                node.child_by_field_name("declarator"), src
            )
            if not name:
                return None

            if "::" in name:
                parent, _, name = name.rpartition("::")
                return ("function", name, parent.replace("::", "."))

            return ("function", name)

        kind = self.class_types.get(t)
        if kind and node.child_by_field_name("body") is not None:
            name = self._field_text(node, "name", src)

            if not name and node.parent is not None \
                    and node.parent.type == "type_definition":
                # typedef struct { ... } Name;
                name = self._declarator_name(
                    node.parent.child_by_field_name("declarator"), src
                )

            return (kind, name or "<anonymous>")

        return None


class CTracebackHandler(TracebackHelper):
    """
    Crash report for a compiled C/C++ program, read from either:

      * gdb: the program is run as `gdb --batch -ex run -ex bt` (capture()),
        and the backtrace printed at the signal is read
        ("Program received signal SIGSEGV" ... "#0  f (x=1) at /p/a.c:12");
      * a sanitizer report in the program's own stderr (built with
        -fsanitize=address/undefined; no debugger needed): the
        "ERROR: AddressSanitizer: ..." / "a.c:3:5: runtime error: ..." line
        is the reason, the first stack the traceback, and later stacks
        ("allocated by thread T0 here:", "freed by ...") extra sections.

    Needs a binary built with -g so frames have file:line. Without gdb on
    PATH capture() runs the program directly (only a sanitizer report can
    then be read). See TracebackHelper for the report layout.
    """

    SIGNAL_RE = re.compile(r"received signal (?P<sig>SIG\w+), (?P<desc>.+?)\.?\s*$")
    GDB_FRAME_RE = re.compile(r"^#(?P<n>\d+)\s+(?P<body>.*)$")
    SAN_FRAME_RE = re.compile(r"^\s+#\d+\s+0x[0-9a-fA-F]+\s+(?:in\s+)?(?P<body>.*)$")
    SAN_ERROR_RE = re.compile(r"^(?:==\d+==)?ERROR: (?P<tool>\w+Sanitizer): (?P<msg>.*)$")
    UBSAN_RE = re.compile(r"^(?P<file>.+?):(?P<line>\d+):(?P<col>\d+): runtime error: (?P<msg>.*)$")
    SAN_DETAIL_RE = re.compile(r"(?:is located |^(?:==\d+==)?(?:The signal is caused|Hint: ))")
    ASSERT_RE = re.compile(r"Assertion [`'].+' failed\.")
    NOISE_RE = re.compile(
        r"^(?:__GI_|__pthread_kill|pthread_kill|raise|abort|__assert_fail|__cxa_throw|"
        r"__cxa_rethrow|_Unwind_|std::terminate|__gnu_cxx::__verbose_terminate|\?\?)"
    )
    SIGNAL_TEXT = {
        "SIGSEGV": "segmentation fault: invalid memory access",
        "SIGBUS": "bus error: misaligned or invalid memory access",
        "SIGFPE": "arithmetic error, e.g. integer division by zero",
        "SIGABRT": "abort: failed assert, uncaught exception or std::terminate",
        "SIGILL": "illegal instruction",
    }

    def __init__(self, executable, project_root=None, stop_at_imported=False,
                 exclude_paths=None, gdb="gdb"):
        """
        Inputs: executable (str|Path) - the compiled program; project_root
        (str|Path|None) - frames in files under it are project frames
        (default: cwd); stop_at_imported (bool) - hide non-project frames;
        exclude_paths (list|None) - folders never counted as project;
        gdb (str) - debugger executable.
        Output: None.
        """
        super().__init__(executable, project_root, stop_at_imported, exclude_paths)
        self.gdb = gdb

    # ---- running ---------------------------------------------------------

    def debugger_available(self) -> bool:
        """Inputs: none. Output: bool - the gdb executable is on PATH."""
        return shutil.which(self.gdb) is not None

    def command(self, *args) -> list[str]:
        """
        Inputs: args - program arguments.
        Output: list[str] - the program run under gdb in batch mode (no
        .gdbinit, no debuginfod download, backtrace of at most 64 frames
        when it stops); the plain program when gdb is not available.
        """
        program = [self.executable, *map(str, args)]
        if not self.debugger_available():
            return program
        return [
            self.gdb, "-nx", "--batch",
            "-ex", "set debuginfod enabled off",
            "-ex", "set pagination off",
            "-ex", "set print frame-arguments scalars",
            "-ex", "run",
            "-ex", "bt 64",
            "--args", *program,
        ]

    def environment(self) -> dict:
        """Inputs: none. Output: dict - the current environment with DEBUGINFOD_URLS emptied."""
        env = dict(os.environ)
        env["DEBUGINFOD_URLS"] = ""
        return env

    # ---- parsing ---------------------------------------------------------

    def parse(self, output: str) -> TraceReport | None:
        """
        Inputs: output (str) - stderr of the program, or the output of a gdb run.
        Output: TraceReport|None - from a sanitizer report if there is one,
        else from a gdb backtrace; None when neither is found (e.g. the
        program did not crash under gdb).
        """
        lines = (output or "").splitlines()
        return self._parse_sanitizer(lines) or self._parse_gdb(lines)

    def _exception_reason(self, lines: list[str]) -> str | None:
        """
        Inputs: lines (list[str]) - the output.
        Output: str|None - a reason line from a language runtime message (C
        has none; CppTracebackHandler reads uncaught exceptions here).
        """
        return None

    def _reason(self, lines: list[str], signal: tuple[str, str] | None) -> list[str]:
        """
        Inputs: lines (list[str]); signal ((name, description)|None) - from gdb.
        Output: list[str] - "RuntimeError: ..." (uncaught exception, failed
        assert, or the signal) plus a "(signal ...)" line when the first
        line does not name it.
        """
        lines = [l for l in lines if not self.GDB_FRAME_RE.match(l)]   # bt text is not a message
        head = self._exception_reason(lines)
        if head is None:
            failed = next((l.strip() for l in lines if self.ASSERT_RE.search(l)), None)
            if failed:
                head = "RuntimeError: assertion failed: " + self.relativize(failed)
        if head is None and signal:
            name, desc = signal
            head = f"RuntimeError: {name} ({self.SIGNAL_TEXT.get(name, desc)})"
        out = [head or "RuntimeError: the program crashed"]
        if signal and signal[0] not in out[0]:
            out.append(f"(signal {signal[0]}: {signal[1]})")
        return out

    def _parse_gdb(self, lines: list[str]) -> TraceReport | None:
        """
        Inputs: lines (list[str]) - output of a gdb batch run.
        Output: TraceReport|None - the signal, reason and the `bt` frames
        printed after it (the program's own output is never read as frames:
        frames are only taken after the "received signal" line, from #0 on).
        """
        signal, frames, started = None, [], False
        for line in lines:
            if signal is None:
                m = self.SIGNAL_RE.search(line)
                if m:
                    signal = (m.group("sig"), m.group("desc"))
                continue
            fm = self.GDB_FRAME_RE.match(line)
            if fm and (started or fm.group("n") == "0"):
                started = True
                frames.append(self._gdb_frame(fm.group("body")))
        if signal is None or not frames:
            return None
        return TraceReport(self._reason(lines, signal), frames)

    def _gdb_frame(self, body: str) -> Frame:
        """
        Inputs: body (str) - a gdb frame line without "#N", e.g.
        "0x5555 in walk (n=0x0) at /p/src/a.cpp:5" or
        "0x7fff in ?? () from /lib/x86_64-linux-gnu/libstdc++.so.6".
        Output: Frame.
        """
        body = re.sub(r"^0x[0-9a-fA-F]+\s+in\s+", "", body.strip())
        m = re.match(r"^(?P<func>.*)\s+at\s+(?P<file>\S.*?):(?P<line>\d+)$", body)
        if m:
            return Frame(m.group("func").strip(), self.resolve_path(m.group("file")),
                         int(m.group("line")), f"{m.group('file')}:{m.group('line')}")
        m = re.match(r"^(?P<func>.*?)\s+from\s+(?P<lib>\S+)$", body)
        if m:
            return Frame(m.group("func").strip(), None, None, m.group("lib"))
        return Frame(body)

    def _san_frame(self, body: str) -> Frame:
        """
        Inputs: body (str) - a sanitizer frame without "#N 0x...", e.g.
        "overflow(int) /p/src/a.cpp:14", "main /p/main.cpp:13:5" or
        "_start (/p/app+0x64e4) (BuildId: ...)".
        Output: Frame.
        """
        body = re.sub(r"\s*\(BuildId: [0-9a-fA-F]+\)\s*$", "", body.strip())
        m = re.match(r"^(?P<func>.*?)\s*\((?P<mod>[^()]+)\+0x[0-9a-fA-F]+\)$", body)
        if m:
            return Frame(m.group("func").strip() or "??", None, None, m.group("mod"))
        m = re.match(r"^(?P<func>.+?)\s+(?P<file>\S+?):(?P<line>\d+)(?::\d+)?$", body)
        if m:
            return Frame(m.group("func").strip(), self.resolve_path(m.group("file")),
                         int(m.group("line")), f"{m.group('file')}:{m.group('line')}")
        return Frame(body)

    def _parse_sanitizer(self, lines: list[str]) -> TraceReport | None:
        """
        Inputs: lines (list[str]) - stderr of a sanitizer build.
        Output: TraceReport|None - reason = the first sanitizer error (later
        ones and detail lines such as "... is located 8 bytes after 12-byte
        region" follow it); frames = the first stack; sections = the later
        stacks with the line above each as title. None when stderr holds no
        sanitizer error.
        """
        errors, details = [], []
        for line in lines:
            s = line.strip()
            m = self.SAN_ERROR_RE.match(s)
            if m:
                msg = re.sub(r"\s+at pc 0x\S+.*$", "", m.group("msg"))
                msg = re.sub(r"\s*\(pc 0x[^)]*\)", "", msg)
                errors.append(f"{m.group('tool')}: {msg.strip()}")
                continue
            u = self.UBSAN_RE.match(s)
            if u:
                where = f"{self.relativize(u.group('file'))}:{u.group('line')}:{u.group('col')}"
                errors.append(f"UndefinedBehaviorSanitizer: {u.group('msg').strip()} at {where}")
                continue
            if self.SAN_DETAIL_RE.search(s):
                details.append(re.sub(r"^==\d+==", "", s))
        if not errors:
            return None

        stacks: list[tuple[str, list[Frame]]] = []
        title, current = "", None
        for line in lines:
            fm = self.SAN_FRAME_RE.match(line)
            if fm:
                if current is None:
                    current = []
                    stacks.append((title, current))
                current.append(self._san_frame(fm.group("body")))
                continue
            current = None
            if line.strip():
                title = re.sub(r"^==\d+==", "", line.strip())

        reason = ["RuntimeError: " + errors[0]] + errors[1:3]
        first_title = stacks[0][0] if stacks else ""
        if first_title and not self.SAN_ERROR_RE.match(first_title) \
                and not self.UBSAN_RE.match(first_title) and first_title not in details:
            reason.append(first_title)
        reason += details[:3]
        frames = stacks[0][1] if stacks else []
        return TraceReport(reason, frames, stacks[1:])
