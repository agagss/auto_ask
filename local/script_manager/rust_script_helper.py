import os
import re
from pathlib import Path

from .treesitter_script_helper import TreeSitterScriptHelper
from .traceback_helper import Frame, TraceReport, TracebackHelper


class RustScriptHelper(TreeSitterScriptHelper):
    """
    Rust via tree-sitter-rust: functions, structs, enums, unions, traits,
    `impl` blocks (named after the implemented type), inline modules and
    `macro_rules!`. #[attributes] and doc comments directly above an item
    are part of its unit. Methods are reachable through definitions() with
    the impl type or trait as parent ("Parser.parse").
    """

    language = "rust"
    extensions = (".rs",)

    grammar_module = "tree_sitter_rust"
    pip_name = "tree-sitter-rust"

    leading_types = ("attribute_item",)

    _TYPE_KINDS = {
        "struct_item": "struct",
        "enum_item": "enum",
        "union_item": "union",
        "trait_item": "trait",
    }

    def _describe(self, node, src):
        """
        Inputs: node (Node); src (bytes).
        Output: (kind, name) for items listed above, else None. Bodiless
        `mod x;` and trait method signatures are not reported.
        """
        t = node.type

        if t == "function_item":
            name = self._field_text(node, "name", src)
            return ("function", name) if name else None

        if t in self._TYPE_KINDS:
            name = self._field_text(node, "name", src)
            return (self._TYPE_KINDS[t], name) if name else None

        if t == "impl_item":
            text = self._field_text(node, "type", src)
            m = re.match(r"[A-Za-z_][\w:]*", text.lstrip("&* "))
            return ("impl", m.group(0) if m else (text or "<anonymous>"))

        if t == "mod_item":
            if node.child_by_field_name("body") is None:
                return None
            name = self._field_text(node, "name", src)
            return ("mod", name) if name else None

        if t == "macro_definition":
            name = self._field_text(node, "name", src)
            return ("macro", name) if name else None

        return None


class RustTracebackHandler(TracebackHelper):
    """
    Crash report for a Rust program from its panic message and backtrace
    (capture() sets RUST_BACKTRACE=1):

        thread 'main' panicked at src/util.rs:1:43:
        index out of bounds: the len is 3 but the index is 10
        stack backtrace:
           3: app::util::pick
                     at ./src/util.rs:1:43

    becomes "RuntimeError: panic in thread 'main' at src/util.rs:1:43: index
    out of bounds: ..." and a traceback of the crate's own frames (std /
    core frames under /rustc/... and crates from ~/.cargo are library
    frames). The old one-line format ("panicked at 'msg', src/main.rs:5:13")
    and `cargo test` failures are read too; without a backtrace the panic
    location alone is listed. "fatal runtime error: ..." (e.g. stack
    overflow) gives a reason without frames.
    """

    PANIC_RE = re.compile(r"^thread '(?P<thread>[^']*)'(?: \(\d+\))? panicked at (?P<rest>.*)$")
    OLD_PANIC_RE = re.compile(r"^'(?P<msg>.*)', (?P<loc>\S+:\d+:\d+)$")
    FRAME_RE = re.compile(r"^\s*\d+:\s+(?:0x[0-9a-fA-F]+ - )?(?P<func>\S.*)$")
    AT_RE = re.compile(r"^\s+at\s+(?P<file>.+?):(?P<line>\d+)(?::\d+)?\s*$")
    FATAL_RE = re.compile(r"^(?:thread '[^']*' .*?)?fatal runtime error: (?P<msg>.*)$")
    HASH_RE = re.compile(r"::h[0-9a-f]{16}$")
    NOISE_RE = re.compile(r"rust_begin_unwind|^core::panicking::panic_fmt$|^std::panicking::")
    MAX_MESSAGE_LINES = 6

    def __init__(self, executable, project_root=None, stop_at_imported=False,
                 exclude_paths=None, cargo="cargo"):
        """
        Inputs: executable (str|Path) - the compiled binary, or a crate folder
        / its Cargo.toml (then capture() uses `cargo run`); project_root
        (str|Path|None) - the crate / workspace root (backtrace paths are
        relative to it; default: cwd); stop_at_imported (bool) - hide
        non-project frames; exclude_paths (list|None); cargo (str).
        Output: None.
        """
        super().__init__(executable, project_root, stop_at_imported, exclude_paths)
        self.cargo = cargo

    def command(self, *args) -> list[str]:
        """
        Inputs: args - program arguments.
        Output: list[str] - `cargo run --quiet --manifest-path <Cargo.toml> --
        <args>` for a crate folder / Cargo.toml, else the binary itself.
        """
        exe = Path(self.executable)
        if exe.is_dir() or exe.name == "Cargo.toml":
            manifest = exe / "Cargo.toml" if exe.is_dir() else exe
            return [self.cargo, "run", "--quiet", "--manifest-path", str(manifest),
                    "--", *map(str, args)]
        return [str(exe), *map(str, args)]

    def environment(self) -> dict:
        """Inputs: none. Output: dict - the current environment with RUST_BACKTRACE on (1 unless it is "full")."""
        env = dict(os.environ)
        if env.get("RUST_BACKTRACE") not in ("1", "full"):
            env["RUST_BACKTRACE"] = "1"
        return env

    def parse(self, output: str) -> TraceReport | None:
        """
        Inputs: output (str) - stderr of the program (or of cargo run / cargo test).
        Output: TraceReport|None - the first panic with its backtrace, a
        fatal runtime error without frames, or None when there is neither.
        """
        lines = (output or "").splitlines()
        start = next((i for i, l in enumerate(lines) if self.PANIC_RE.match(l.strip())), None)
        if start is None:
            fatal = next((self.FATAL_RE.match(l.strip()) for l in lines
                          if self.FATAL_RE.match(l.strip())), None)
            return TraceReport([f"RuntimeError: {fatal.group('msg')}"]) if fatal else None

        m = self.PANIC_RE.match(lines[start].strip())
        thread, rest = m.group("thread"), m.group("rest").strip()
        old = self.OLD_PANIC_RE.match(rest)
        i = start + 1
        if old:
            loc, message = old.group("loc"), [old.group("msg")]
        else:
            loc, message = rest.rstrip(":"), []
            while i < len(lines):
                s = lines[i]
                if s.strip() in ("stack backtrace:",) or s.startswith("note: ") \
                        or self.PANIC_RE.match(s.strip()):
                    break
                message.append(s.rstrip())
                i += 1
            while message and not message[-1].strip():
                message.pop()

        loc = self.relativize(loc)
        first = message[0].strip() if message else "(no message)"
        reason = [f"RuntimeError: panic in thread '{thread}' at {loc}: {first}"]
        reason += message[1:self.MAX_MESSAGE_LINES]

        frames = self._backtrace(lines, i)
        if not frames:
            file, _, line_col = loc.partition(":")
            line = line_col.split(":", 1)[0]
            frames = [Frame("(panic location)", self.resolve_path(file),
                            int(line) if line.isdigit() else None, loc)]
        return TraceReport(reason, frames)

    def _backtrace(self, lines: list[str], i: int) -> list[Frame]:
        """
        Inputs: lines (list[str]); i (int) - where to look for
        "stack backtrace:" (the next few lines).
        Output: list[Frame] - the frames, innermost first ([] when there is
        no backtrace). Symbol hashes ("::h0123...") are removed.
        """
        while i < len(lines) and lines[i].strip() != "stack backtrace:":
            if self.PANIC_RE.match(lines[i].strip()):
                return []
            i += 1
        i += 1
        frames: list[Frame] = []
        while i < len(lines):
            fm = self.FRAME_RE.match(lines[i])
            if not fm:
                break
            frame = Frame(self.HASH_RE.sub("", fm.group("func").strip()))
            at = self.AT_RE.match(lines[i + 1]) if i + 1 < len(lines) else None
            if at:
                frame.path = self.resolve_path(at.group("file"))
                frame.line = int(at.group("line"))
                frame.where = f"{at.group('file')}:{at.group('line')}"
                i += 2
            else:
                i += 1
            frames.append(frame)
        return frames
