import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Frame:
    """
    One stack frame.
    func (str) - the function as the tool printed it (may include arguments);
    path (Path|None) - the resolved source file, None when it is unknown or
    outside the project (and not a real file); line (int|None) - its line;
    where (str) - the raw location text ("/usr/include/c++/13/bits/x.h:12",
    "libstdc++.so.6"), shown for library frames.
    """
    func: str
    path: Path | None = None
    line: int | None = None
    where: str = ""


@dataclass
class TraceReport:
    """
    What a handler read from a crash.
    reason (list[str]) - first line "RuntimeError: ...", then detail lines;
    frames (list[Frame]) - the crashing stack, innermost (most recent call) first;
    sections (list[tuple[str, list[Frame]]]) - extra stacks with a title,
    e.g. where the memory was allocated or freed.
    """
    reason: list[str]
    frames: list[Frame] = field(default_factory=list)
    sections: list[tuple[str, list[Frame]]] = field(default_factory=list)


class TracebackHelper:
    """
    Base of the traceback handlers for tools that print the innermost frame
    first (gdb, the sanitizers, Rust). Same interface as the Python / Java /
    C# / JS handlers:

        handler.capture(*args)   run the program, return the formatted report
        handler.format(output)   raw crash output -> report (or the output as is)
        handler.report(output)   raw crash output -> report, None if nothing was read

    Subclasses implement parse() (and command() for capture()). The report:

        RuntimeError: uncaught exception std::out_of_range: vector::_M_range_check: ...

        Traceback (most recent call first):
          [library] std::vector<int>::at (stl_vector.h:1199)
          src/parser.cpp:10 in pick (v=..., i=10)
          main.cpp:8 in run (mode=1)
          (12 library frames hidden)

    Project frames (files under project_root and not under exclude_paths)
    are shown with paths relative to project_root, so the pipeline can find
    those files by name and put their code in the next prompt. With
    stop_at_imported the other frames are hidden, except the library call
    the crash happened in (the frame just inside the first project frame);
    when no frame is a project frame, every frame is shown.
    """

    HEADER = "Traceback (most recent call first):"
    MAX_FRAMES = 12            # frames listed for the crashing stack
    MAX_SECTION_FRAMES = 4     # project frames listed per extra stack
    MAX_SECTIONS = 3           # extra stacks listed
    MAX_FUNC_CHARS = 160       # longer function texts (long arguments) are cut
    NOISE_RE: re.Pattern | None = None   # library frames never named as "the call"

    def __init__(self, executable=None, project_root=None,
                 stop_at_imported=False, exclude_paths=None):
        """
        Inputs: executable (str|Path|None) - the program capture() runs;
        project_root (str|Path|None) - frames in files under it are project
        frames (default: cwd); stop_at_imported (bool) - hide non-project
        frames; exclude_paths (list|None) - folders never counted as project.
        Output: None.
        """
        self.executable = str(executable) if executable is not None else ""
        self.project_root = Path(project_root or Path.cwd()).resolve()
        self.stop_at_imported = stop_at_imported
        self.exclude_paths = [Path(p).resolve() for p in (exclude_paths or [])]

    # ---- running ---------------------------------------------------------

    def command(self, *args) -> list[str]:
        """
        Inputs: args - command-line arguments for the program.
        Output: list[str] - the command capture() runs. Implemented per tool.
        """
        raise NotImplementedError

    def environment(self) -> dict:
        """Inputs: none. Output: dict - environment for capture() (default: the current one)."""
        return dict(os.environ)

    def capture_raw(self, *args, cwd=None, timeout=None) -> str | None:
        """
        Inputs: args - program arguments; cwd (str|Path|None); timeout (int|None, sec).
        Output: str|None - stdout + stderr of command(*args) (stdin closed),
        or None when it could not be run or timed out.
        """
        try:
            proc = subprocess.run(
                self.command(*args), cwd=cwd, capture_output=True, text=True,
                errors="replace", timeout=timeout, stdin=subprocess.DEVNULL,
                env=self.environment(),
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return proc.stdout + "\n" + proc.stderr

    def capture(self, *args, stop_at_imported=None, cwd=None, timeout=None) -> str:
        """
        Inputs: args - program arguments; stop_at_imported (bool|None) -
        overrides the instance setting; cwd, timeout - as capture_raw().
        Output: str - the formatted report of the run (see format()).
        """
        raw = self.capture_raw(*args, cwd=cwd, timeout=timeout)
        if raw is None:
            return "RuntimeError: the program could not be run (tool missing or timed out)"
        return self.format(raw, stop_at_imported=stop_at_imported)

    # ---- formatting ------------------------------------------------------

    def parse(self, output: str) -> TraceReport | None:
        """
        Inputs: output (str) - raw output of a crashed run.
        Output: TraceReport|None - None when no crash report is found.
        Implemented per tool.
        """
        raise NotImplementedError

    def report(self, output: str, stop_at_imported=None) -> str | None:
        """
        Inputs: output (str); stop_at_imported (bool|None) - overrides the
        instance setting.
        Output: str|None - the rendered report, None when parse() found nothing.
        """
        rep = self.parse(output or "")
        if rep is None:
            return None
        stop = self.stop_at_imported if stop_at_imported is None else stop_at_imported
        return self.render(rep, stop)

    def format(self, output: str, stop_at_imported=None) -> str:
        """
        Inputs: output (str); stop_at_imported (bool|None).
        Output: str - the report, or the stripped output unchanged when no
        crash report could be read from it.
        """
        return self.report(output, stop_at_imported) or (output or "").strip()

    def render(self, rep: TraceReport, stop: bool) -> str:
        """
        Inputs: rep (TraceReport); stop (bool) - hide non-project frames.
        Output: str - reason lines, the crashing stack, then each extra stack
        that has project frames.
        """
        lines = list(rep.reason)
        if rep.frames:
            lines += ["", self.HEADER]
            lines += ["  " + t for t in self._frame_lines(rep.frames, stop, self.MAX_FRAMES)]
        shown = 0
        for title, frames in rep.sections:
            if shown >= self.MAX_SECTIONS:
                break
            body = self._frame_lines(frames, True, self.MAX_SECTION_FRAMES, section=True)
            if body:
                lines += ["", title.rstrip(":").strip() + ":"] + ["  " + t for t in body]
                shown += 1
        return "\n".join(lines)

    def _frame_lines(self, frames: list[Frame], stop: bool, limit: int,
                     section: bool = False) -> list[str]:
        """
        Inputs: frames (list[Frame]) - innermost first; stop (bool) - project
        frames only (plus the library call the crash happened in); limit
        (int) - most frames listed; section (bool) - an extra stack: only its
        project frames, nothing when it has none.
        Output: list[str] - one text per frame, plus "... N more" / "(N
        library frames hidden)" notes.
        """
        project = [i for i, f in enumerate(frames) if self.is_project_frame(f)]
        if section and not project:
            return []

        if not stop or not project:
            picked = list(range(len(frames)))
        else:
            picked = list(project)
            first = project[0]
            if not section and first > 0 and not self._is_noise(frames[first - 1]):
                picked.insert(0, first - 1)

        out = [self.frame_text(frames[i]) for i in picked[:limit]]
        if len(picked) > limit:
            out.append(f"... {len(picked) - limit} more frame(s)")
        hidden = len(frames) - len(picked)
        if hidden and not section:
            out.append(f"({hidden} library frame(s) hidden)")
        return out

    def _is_noise(self, frame: Frame) -> bool:
        """Inputs: frame (Frame). Output: bool - its function matches NOISE_RE."""
        return bool(self.NOISE_RE and self.NOISE_RE.search(frame.func))

    def frame_text(self, frame: Frame) -> str:
        """
        Inputs: frame (Frame).
        Output: str - "src/a.cpp:12 in f (x=1)" for a project frame, else
        "[library] f (file.h:12)" / "[library] f (libfoo.so)".
        """
        func = self.relativize(frame.func.strip()) or "??"
        if len(func) > self.MAX_FUNC_CHARS:
            func = func[:self.MAX_FUNC_CHARS - 3] + "..."
        if self.is_project_frame(frame):
            line = f":{frame.line}" if frame.line else ""
            return f"{self.rel(frame.path)}{line} in {func}"
        where = frame.where.strip()
        if where:
            name, _, line = where.rpartition(":")
            where = (f"{Path(name).name}:{line}" if name and line.isdigit()
                     else Path(where).name)
        return f"[library] {func}" + (f" ({where})" if where else "")

    # ---- paths -----------------------------------------------------------

    def resolve_path(self, text: str) -> Path | None:
        """
        Inputs: text (str) - a file path as printed by the tool.
        Output: Path|None - the resolved file: an absolute path as is, a
        relative one only when it exists under project_root (so a library's
        "./nptl/pthread_kill.c" never counts as a project file); None for
        "??", "<...>" and anything unresolvable.
        """
        text = (text or "").strip()
        if not text or text.startswith(("<", "??")):
            return None
        try:
            path = Path(text)
            if path.is_absolute():
                return path.resolve()
            candidate = self.project_root / path
            return candidate.resolve() if candidate.exists() else None
        except (OSError, ValueError):
            return None

    def is_project_file(self, path: Path | None) -> bool:
        """Inputs: path (Path|None). Output: bool - under project_root and not excluded."""
        if path is None:
            return False
        try:
            path.relative_to(self.project_root)
        except ValueError:
            return False
        return not self.is_excluded(path)

    def is_excluded(self, path: Path) -> bool:
        """Inputs: path (Path). Output: bool - under (or equal to) one of exclude_paths."""
        for excluded in self.exclude_paths:
            if path == excluded or excluded in path.parents:
                return True
        return False

    def is_project_frame(self, frame: Frame) -> bool:
        """Inputs: frame (Frame). Output: bool - its file is a project file."""
        return self.is_project_file(frame.path)

    def rel(self, path: Path) -> str:
        """Inputs: path (Path). Output: str - posix path relative to project_root (absolute if outside)."""
        try:
            return path.relative_to(self.project_root).as_posix()
        except ValueError:
            return str(path)

    def relativize(self, text: str) -> str:
        """Inputs: text (str). Output: str - text with project_root prefixes removed."""
        prefix = str(self.project_root) + os.sep
        return text.replace(prefix, "").replace(prefix.replace("\\", "/"), "")
