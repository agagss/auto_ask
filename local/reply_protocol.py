import json
import os
import re
import shutil
import warnings
from pathlib import Path

from llm.protocols.protocol_mixin import (FORMAT_FIX_PROMPT, WAIT_SIGNAL, FuzzyHeaderPattern,
                                          header_format)
from local.ignore_rules import IgnoreRules
from local.file_ops_protocol import FileOpError, check_protected, parse_file_op_window
from local.image_protocol import ImageMatrixError, matrix_to_image_bytes, parse_image_window



class ReplyProtocol:
    """
    Logic shared by ChatSession, CodingAgent and DocumentAgent:

      * reply cleanup   (code windows, code fences, README block, the
                        task-checklist window)
      * header parsing  (`path%%%[[kind, name], ...]`, one part per code window,
                        header-delimited blocks for legacy one-window replies,
                        `### Test case:path%%N` rewrites and `### Test removed:N`,
                        `### This is a new img file:path.png` image windows,
                        `### This is a file deletion:path` and
                        `### This is a file move:[old, new]` windows)
      * file writing    (file deletions and moves - local/file_ops_protocol.py,
                        done first; new files, hierarchy edits, a syntax guard
                        per edit, every applied part written at once and put
                        in the session's file history right away, images
                        from an [r,g,b] matrix - local/image_protocol.py); every part
                        that is not applied is recorded in self.apply_errors so
                        it can be sent back to the LLM
      * request parsing (`### extra file needed`, `### external action needed`,
                        `### task finished`) - from the start of the reply's
                        first window, or of any window when the reply writes no
                        file at all; never from a file's content
      * local file search for extra-file requests

    The host class must provide:
        self.log_dir        (str)
        self.chat_title     (str | None)
        self.script_helper  (ScriptManager)
    and may provide `self.base_dir` (defaults to ".") and
    `self.context_exclude` (the Ignore list, see search_local_files).
    """

    # Control lines. They must start a line; control_match() also requires
    # them to open the reply's first code window (or, in a reply that writes no
    # file, any window).
    # A request window: "### I need: <item>" lines (the old "### extra file needed:
    # <file>" line is still read the same way).
    EXTRA_SCRIPT_RE = re.compile(
        r"^[ \t]*###[ \t]*(?:extra file needed|i[ \t]+need)[ \t]*:[ \t]*(?P<spec>.*)",
        re.IGNORECASE | re.DOTALL | re.MULTILINE,
    )
    EXTERNAL_ACTION_RE = re.compile(
        r"^[ \t]*###[ \t]*external action needed:[ \t]*(?P<spec>.*)",
        re.IGNORECASE | re.DOTALL | re.MULTILINE,
    )
    FINISHED_RE = re.compile(
        r"^[ \t]*###[ \t]*task finished:[ \t]*(?P<spec>.*)",
        re.IGNORECASE | re.DOTALL | re.MULTILINE,
    )
    # The reply to a message that says more follows (protocol_mixin.WAIT_SIGNAL).
    WAIT_SIGNAL_RE = re.compile(
        r"^[ \t]*###[ \t]*this[ \t]+is[ \t]+waiting[ \t]+for[ \t]+(?:the[ \t]+)?later[ \t]+"
        r"file[ \t]+parts?[ \t]+signal",
        re.IGNORECASE,
    )
    # Table queries, run by local/table_helper.py and answered with the result.
    # SQL (default, DuckDB): "### This is a table query: <file(s)>" (also "sql
    # query"), then ONE read-only SQL statement.
    TABLE_SQL_RE = re.compile(
        r"^[ \t]*###[ \t]*(?:this is an?[ \t]+)?(?:table|sql|duckdb)[ \t]+query[ \t]*:"
        r"[ \t]*(?P<spec>.*)",
        re.IGNORECASE | re.DOTALL | re.MULTILINE,
    )
    # A Python query ("### This is a csv-style query: ..."): recognised only so it
    # can be refused (only SQL runs) instead of being taken for a code window.
    TABLE_QUERY_RE = re.compile(
        r"^[ \t]*###[ \t]*(?:this is an?[ \t]+)?(?:csv-style|csv|python)[ \t]+query[ \t]*:"
        r"[ \t]*(?P<spec>.*)",
        re.IGNORECASE | re.DOTALL | re.MULTILINE,
    )
    # One request line of a request window (one item per line).
    EXTRA_LINE_RE = re.compile(
        r"^[ \t]*###[ \t]*(?:extra file needed|i[ \t]+need)[ \t]*:[ \t]*(?P<spec>.*)$",
        re.IGNORECASE)
    # The item a "### I need:" line names (NEED_PROMPT): folder hierarchy, file
    # hierarchy: <file>, file summary: <data file>, file content: <file>[: parts],
    # session task, current task list, full traceback.
    NEED_ITEM_RE = re.compile(
        r"^[ \t]*(?P<kind>folder[ \t]+hierarchy|file[ \t]+hierarchy|file[ \t]+summary"
        r"|file[ \t]+content"
        r"|session[ \t]+task|(?:current[ \t]+)?task[ \t]+list|full[ \t]+traceback)\b"
        r"[ \t]*:?[ \t]*(?P<rest>.*)$",
        re.IGNORECASE | re.DOTALL)
    # Request keys for the items that are not files (they cannot clash with a path).
    NEED_FOLDER = "@folder hierarchy"
    NEED_TASK = "@session task"
    NEED_TASK_LIST = "@current task list"
    NEED_TRACEBACK = "@full traceback"
    NEED_SPECIAL = {"folder hierarchy": NEED_FOLDER, "session task": NEED_TASK,
                    "task list": NEED_TASK_LIST, "current task list": NEED_TASK_LIST,
                    "full traceback": NEED_TRACEBACK}
    EXTRA_TOKEN_RE = re.compile(r"\[[^\[\]]*\]|[\w./\\-]+\.\w+")
    # The first word of a request line (the file it asks for, quotes allowed).
    EXTRA_HEAD_RE = re.compile(r"[ \t]*[`'\"]?(?P<path>[^\s`'\":,;\[\]]+)[`'\"]?")
    # First line of a window that drops a test: "### Test removed:3" (content = reason).
    TEST_REMOVED_RE = re.compile(
        r"^[ \t]*###[ \t]*test[ \t]+removed[ \t]*:?[ \t]*#?[ \t]*(?P<id>\d+)[ \t]*(?:###)?[ \t]*$",
        re.IGNORECASE,
    )

    FENCE_LINE_RE = re.compile(r"^[ \t]*```\w*[ \t]*$", re.MULTILINE)
    # Opening fence of a code window: >= 3 backticks or tildes, optional info string.
    FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}(?P<fence>`{3,}|~{3,})(?P<info>[^\r\n]*)$")
    README_RE = re.compile(r"\A\s*'''(.*?)'''\s*\n?", re.DOTALL)
    LEADING_BLANK_LINES_RE = re.compile(r"\A(?:[ \t]*\r?\n)+")

    # In an extra-file request line, the first word is always the file asked
    # for (when it looks like a path: it has a "." or a "/", or is one of
    # EXTENSIONLESS_FILES). A later word (the legacy "a.py, b.py" line) counts
    # as another file only when it has a "/" or ends in one of these, so words
    # of prose on the line are not taken for files.
    REQUEST_FILE_EXTS = (
        ".py", ".cs", ".csproj", ".c", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh", ".hxx",
        ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".java", ".go", ".rs", ".tex",
        ".lean", ".html", ".htm", ".css", ".scss", ".xml", ".json", ".toml", ".mod",
        ".md", ".txt", ".rst", ".yml", ".yaml", ".ini", ".cfg", ".conf", ".env",
        ".sh", ".bat", ".ps1", ".sql", ".csv", ".svg", ".gradle", ".kts", ".sln",
        ".props", ".bib", ".sty", ".cls", ".lock", ".tsv", ".xlsx", ".xlsm", ".xls",
        ".parquet", ".duckdb", ".sqlite", ".sqlite3", ".db", ".jsonl", ".ndjson",
    )
    EXTENSIONLESS_FILES = {"Makefile", "makefile", "Dockerfile", "Procfile", "Gemfile",
                           "Rakefile", "Jenkinsfile", "Vagrantfile", "LICENSE", "README"}

    SEARCH_SKIP_DIRS = {
        "__pycache__", ".git", ".hg", ".venv", "venv", "env",
        "node_modules", "log", ".mypy_cache", ".pytest_cache", ".autotest",
    }
    IGNORED_FILE_NOTE = ("it is in the Ignore list of this project (or outside its "
                         "Include list), so it is not shared; do not create it or ask "
                         "for it again")

    # Reject an edit that makes a file stop parsing (the file must have parsed
    # before it). Python is checked with compile(); other languages with their
    # tree-sitter grammar when it is installed; unknown file types are not checked.
    SYNTAX_GUARD = True
    PYTHON_EXTS = (".py", ".pyw", ".pyi")
    OP_VERBS = {"modified": "modify", "deleted": "delete", "added": "add after"}

    # file extension -> agent kind
    EXT_TO_AGENT = {
        ".py": "python", ".pyw": "python", ".pyi": "python",
        ".cs": "csharp", ".csproj": "csharp",
        ".lean": "lean",
        ".tex": "latex",
        ".java": "java",
        ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
        ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".c++": "cpp",
        ".hpp": "cpp", ".hh": "cpp", ".hxx": "cpp", ".h": "cpp",
        ".html": "web", ".htm": "web", ".css": "web",
        ".go": "go",
        ".md": "markdown", ".markdown": "markdown",
        ".txt": "text",
    }
    # Document kinds: in an LLM reply they only win when no code file is named
    # (a README.md next to Python files is still a Python project).
    DOC_AGENT_KINDS = {"markdown", "text"}
    AGENT_ALIASES = {
        "md": "markdown",
        "txt": "text", "plain text": "text", "plaintext": "text",
        "py": "python",
        "c#": "csharp", "cs": "csharp", "c-sharp": "csharp",
        "tex": "latex", "document": "latex",
        "java": "java", "jdk": "java",
        "js": "javascript", "node": "javascript", "nodejs": "javascript",
        "c++": "cpp", "cxx": "cpp", "cplusplus": "cpp",
        "html": "web", "web (js+html)": "web", "browser": "web",
        "golang": "go",
    }

    # Any code/test header, matched approximately (see header_op), indented or
    # %-commented too: the path is group "spec" (trailing ### kept).
    ANY_HEADER_RE = FuzzyHeaderPattern(lead=r"[ \t%]*", strip_trailing_hashes=False)

    # A header path is one token: no whitespace, no {placeholder}/<...>, no quotes.
    HEADER_PATH_RE = re.compile(r"[^\s{}<>|\"'`*?]+")

    @classmethod
    def is_real_header(cls, m: re.Match) -> bool:
        """
        Inputs: m (re.Match) - a HEADER_RE (CODE_HEADER_RE) match: group(1) is
        the op ("modified code" ... "test case"), group(2) the spec.
        Output: bool - True if the spec starts with a usable path (one token,
        no {placeholders}). False means the line is file content that only
        looks like a header (a prompt string, a ### comment, a Markdown
        heading) and must not split the reply.
        """
        op = m.group(1).lower().split()[0]
        spec = m.group(2).strip()
        if spec.endswith("###"):
            spec = spec[:-3].rstrip()

        sep = "%%" if op == "test" else "%%%"
        path = spec.split(sep, 1)[0].split("'''", 1)[0].strip()
        return bool(path) and cls.HEADER_PATH_RE.fullmatch(path) is not None

    # ------------------------------------------------------------------
    # Reply cleanup
    # ------------------------------------------------------------------

    @classmethod
    def strip_code_fences(cls, text: str) -> str:
        """
        Inputs: text (str) - raw LLM reply.
        Output: str - text with every ```lang fence line removed.
        """
        return cls.FENCE_LINE_RE.sub("", text)

    @staticmethod
    def split_checklist(text: str) -> tuple[str, str | None]:
        """
        Inputs: text (str) - raw LLM reply.
        Output: (rest, raw) - the reply without its task-checklist window(s), and
        the raw text of the last checklist (None without one). The checklist
        code lives in llm/session/llm_session.py; it is imported here at call
        time, because that module imports this one (a top-level import would be
        circular).
        """
        from llm.session.llm_session import split_checklist
        return split_checklist(text)

    @classmethod
    def split_readme(cls, body: str) -> tuple[str, str]:
        """
        Inputs: body (str) - text following a header line.
        Output: (readme, rest) - the leading '''readme''' block (stripped,
        "" if absent) and the body without it.
        """
        m = cls.README_RE.match(body)
        if not m:
            return "", body
        return m.group(1).strip(), body[m.end():]

    @staticmethod
    def extract_code_window(text: str) -> str:
        """
        Inputs: text (str) - raw LLM reply.
        Output: str - content between the first opening fence of n (>= 3)
        backticks and the closing fence of exactly n backticks. The opening
        fence may carry an info string (```latex); anything before it is
        ignored. Shorter or longer backtick runs inside the window do not
        close it. An unterminated fence returns everything after it. With no
        fence at all, returns the stripped text.
        """
        opening = re.search(r"^[ \t]*(`{3,})[^`\n]*\r?\n", text, re.MULTILINE)
        if not opening:
            return text.strip()

        ticks = opening.group(1)
        rest = text[opening.end():]

        closing = re.search(
            r"^[ \t]*" + ticks + r"(?!`)[ \t]*\r?$", rest, re.MULTILINE
        )
        window = rest[:closing.start()] if closing else rest
        return window.strip("\r\n")

    @classmethod
    def extract_windows(cls, text: str) -> list[str]:
        """
        Inputs: text (str) - raw LLM reply (markdown).
        Output: list[str] - the content of every fenced code window, in reply
        order, fences removed. A window opened with n backticks (or tildes)
        is closed only by a line of >= n of the same character and nothing
        else, so shorter runs inside the content stay content. An unterminated
        window runs to the end of the reply. Text outside windows is dropped.
        [] when the reply has no fence at all.
        A header the LLM wrote outside its window is moved inside when the
        window itself does not start with a ### line: a ### line on the
        opening fence (```### This is a newfile code:a.py) first, else the
        last non-blank line before the fence if it starts with ### (a
        Markdown heading).
        """
        lines = text.splitlines()
        windows: list[str] = []
        outside_last = ""                            # last non-blank line outside windows
        i = 0
        while i < len(lines):
            m = cls.FENCE_OPEN_RE.match(lines[i])
            if not m or (m.group("fence")[0] == "`" and "`" in m.group("info")):
                if lines[i].strip():
                    outside_last = lines[i].strip()
                i += 1
                continue

            fence = m.group("fence")
            closing = re.compile(
                r"^[ \t]{0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}[ \t]*$"
            )
            body: list[str] = []
            i += 1
            while i < len(lines) and not closing.match(lines[i]):
                body.append(lines[i])
                i += 1
            i += 1                                   # skip the closing fence

            first = next((l.strip() for l in body if l.strip()), "")
            if not first.startswith("###"):
                info = m.group("info").strip()
                if info.startswith("###"):
                    body.insert(0, info)
                elif outside_last.startswith("###"):
                    body.insert(0, outside_last)
            outside_last = ""
            windows.append("\n".join(body))
        return windows

    @classmethod
    def clean_code_body(cls, body: str, keep_fences: bool = False) -> str:
        """
        Inputs: body (str) - raw text under a header; keep_fences (bool) -
        True when the body came from a framed code window, so lines starting
        with ``` are real content and are kept.
        Output: str - code only (README removed, and fence lines too unless
        keep_fences), ending with exactly one newline.
        """
        _, body = cls.split_readme(body)
        lines = body.splitlines()
        if not keep_fences:
            lines = [l for l in lines if not l.strip().startswith("```")]
        return "\n".join(lines).strip("\n") + "\n"

    @staticmethod
    def as_lines(body: str) -> list[str]:
        """
        Inputs: body (str).
        Output: list[str] - lines with endings kept, last line newline-terminated.
        """
        lines = body.splitlines(keepends=True)
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        return lines

    # ------------------------------------------------------------------
    # Header parsing
    # ------------------------------------------------------------------
    @classmethod
    def agent_kind_for_path(cls, path) -> str | None:
        """
        Inputs: path (str|Path) - a file name or path.
        Output: str|None - "python"|"csharp"|"lean"|"latex"|"java"|"javascript"|
        "cpp"|"web"|"go"|"markdown"|"text" for its extension, None if the
        extension is unknown.
        """
        name = str(path).strip().strip("'\"`")
        return cls.EXT_TO_AGENT.get(Path(name).suffix.lower())

    @staticmethod
    def split_target(target_filename, folder_name=None) -> tuple[Path, str | None]:
        """
        Inputs: target_filename (str|Path|None); folder_name (str|Path|None) -
        the project folder.
        Output: (folder, rel_file) - folder is absolute; rel_file is the file
        relative to it (posix) or None.
          * folder_name given: folder = it; an absolute file must lie inside it.
          * folder_name missing: folder = the file's parent, rel_file = its name.
          * both missing: (cwd, None).
        Raises ValueError if an absolute file is outside folder_name.
        """
        folder = Path(folder_name).expanduser().resolve() if folder_name else None
        if not target_filename:
            return (folder or Path.cwd().resolve()), None

        f = Path(target_filename).expanduser()
        if folder is None:
            f = f.resolve()
            return f.parent, f.name
        if f.is_absolute():
            try:
                f = f.resolve().relative_to(folder)
            except ValueError:
                raise ValueError(f"target file is outside the folder: {target_filename}")
        return folder, f.as_posix()

    @staticmethod
    def parse_path_range(spec: str) -> tuple[str, int | None, int | None] | None:
        """
        Inputs: spec (str) - "path" or "path%%%start%%%end" (optional trailing ###).
        Output: (path, start, end) with start/end None for whole-file specs;
        None if the spec is malformed or has an invalid range.
        """
        spec = spec.strip()
        if spec.endswith("###"):
            spec = spec[:-3].rstrip()

        parts = [p.strip() for p in spec.split("%%%")]
        path = parts[0] if parts else ""
        if not path:
            return None
        if len(parts) == 1:
            return path, None, None
        if len(parts) >= 3 and parts[1].isdigit() and parts[2].isdigit():
            start, end = int(parts[1]), int(parts[2])
            if start < 1 or end < start:
                return None
            return path, start, end
        return None

    @staticmethod
    def split_header_spec(spec: str, body: str) -> tuple[str, str]:
        """
        Inputs: spec (str) - text after a header's colon, e.g.
        "aaa.tex ''' README: ..." when the LLM puts the README on the header line;
        body (str) - text following the header line.
        Output: (path_spec, body) - path_spec is only the path (or path%%%start%%%end);
        anything from the first ''' on is moved to the front of body so
        split_readme() sees it. Other trailing text is dropped.
        """
        idx = spec.find("'''")
        if idx >= 0:
            return spec[:idx].strip(), spec[idx:] + "\n" + body
        parts = spec.split(None, 1)
        return (parts[0] if parts else ""), body

    @staticmethod
    def split_blocks(text: str, header_re: re.Pattern,
                     keep=None) -> list[tuple[re.Match, str]]:
        """
        Inputs: text (str); header_re (compiled regex matching header lines);
        keep (callable|None) - takes a match, returns False for lines that
        only look like headers; those stay inside the previous body.
        Output: list of (match, body) - body runs from the end of a kept
        header to the start of the next kept one (or end of text). Text
        before the first kept header is dropped.
        """
        matches = [m for m in header_re.finditer(text) if keep is None or keep(m)]
        blocks = []
        for i, m in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            blocks.append((m, text[m.end():end]))
        return blocks

    # ------------------------------------------------------------------
    # File writing
    # ------------------------------------------------------------------

    def safe_path(self, rel_path: str) -> Path:
        """
        Inputs: rel_path (str) - filename from the LLM reply.
        Output: Path inside self.base_dir. Raises ValueError if it escapes it.
        """
        base = Path(getattr(self, "base_dir", ".")).resolve()
        target = (base / rel_path).resolve()
        if base != target and base not in target.parents:
            raise ValueError(f"path escapes base dir: {rel_path}")
        return target

    def _history_note(self, step: str, path: Path) -> None:
        """
        Inputs: step (str) - "before_change" or "after_change"; path (Path) - the file
        an LLM reply is writing.
        Output: None. Tells the session's FileHistory (bot.file_history; an agent
        reaches it through self.bot), so every version of the file is kept and can be
        restored. Does nothing without one; history errors are printed, never raised.
        """
        owner = getattr(self, "bot", None) or self
        history = getattr(owner, "file_history", None)
        if history is None:
            return
        try:
            getattr(history, step)(path)
        except Exception as e:
            print(f"[History] Could not record {path.name}: {e}")

    def write_new_file(self, rel_path: str, body: str) -> Path:
        """
        Inputs: rel_path (str); body (str) - complete file content.
        Output: Path written (parents created, existing file replaced). The content
        before and after is recorded in the session's file history.
        """
        path = self.safe_path(rel_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._history_note("before_change", path)
        path.write_text(body, encoding="utf-8")
        self._history_note("after_change", path)
        print(f"[Agent] Wrote {path}")
        return path

    def apply_new_files(self, items: list[dict]) -> list[Path]:
        """
        Inputs: items (list[dict]) - parsed items; only kind == "newfile" is used.
        Output: list[Path] - files created. Items escaping base_dir are skipped.
        """
        written = []
        for it in items:
            if it.get("kind") != "newfile":
                continue
            try:
                written.append(self.write_new_file(it["path"], it["body"]))
            except ValueError as e:
                print(f"[Parser] {e}. Skipping.")
        return written

    def write_image_file(self, path: Path, data: bytes) -> Path:
        """
        Inputs: path (Path) - resolved target inside the project; data (bytes) -
        the encoded image (from matrix_to_image_bytes).
        Output: Path written (parents created, existing file replaced). The
        change is recorded in the session's file history.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        self._history_note("before_change", path)
        path.write_bytes(data)
        self._history_note("after_change", path)
        print(f"[Agent] Wrote image {path} ({len(data)} bytes)")
        return path

    def apply_image_items(self, items: list[dict], root: Path) -> list[Path]:
        """
        Inputs: items (list[dict]) - output of parse_code_reply(); only
        kind == "image" is used; root (Path) - resolved target_folder.
        Output: list[Path] - images written. An image whose path escapes the
        folder, whose type is not an image type, or whose matrix is bad (not
        rectangular, values outside 0-255, too large) is recorded in
        self.apply_errors; an image identical to the file on disk is added to
        self.unchanged_paths. Does not reset either list (apply_code_items does).
        """
        if not hasattr(self, "apply_errors"):
            self.apply_errors = []
        if not hasattr(self, "unchanged_paths"):
            self.unchanged_paths = []
        resolve = getattr(self, "_resolve", None)
        written = []
        for it in items:
            if it.get("kind") != "image":
                continue
            rel = it["path"]
            try:
                path = resolve(rel, root) if resolve else self.safe_path(rel)
            except ValueError as e:
                self._apply_error(rel, f"{e}; the image was NOT written.")
                continue
            try:
                data = matrix_to_image_bytes(it["body"], path.suffix)
            except ImageMatrixError as e:
                self._apply_error(rel, f"the image was NOT written: {e}")
                continue
            if path.exists() and path.read_bytes() == data:
                print(f"[Parser] {path.name}: no changes.")
                self.unchanged_paths.append(rel)
                continue
            written.append(self.write_image_file(path, data))
        return written

    def _file_op_target(self, rel: str, root: Path) -> Path:
        """
        Inputs: rel (str) - a path from a file deletion / move line; root
        (Path) - resolved target_folder.
        Output: Path - the resolved file. Raises FileOpError (a ValueError)
        when the path is protected (check_protected) or is in the Ignore list /
        outside the Include list (the LLM is never shown such files), and
        ValueError when it escapes the folder.
        """
        check_protected(rel)
        resolve = getattr(self, "_resolve", None)
        path = resolve(rel, root) if resolve else self.safe_path(rel)
        ignore = getattr(self, "context_exclude", None)
        include = getattr(self, "context_include", None)
        if ignore is not None or include:
            rules = IgnoreRules(ignore or (), include=include or ())
            try:
                inside = path.resolve().relative_to(Path(root).resolve())
            except ValueError:
                inside = None
            if inside is not None and not rules.selects(inside):
                raise FileOpError(self.IGNORED_FILE_NOTE)
        return path

    def _delete_file(self, path: Path) -> Path:
        """
        Inputs: path (Path) - resolved file to delete.
        Output: Path - the deleted path. The content before is recorded in the
        session's file history. Raises FileOpError when there is no such file
        or it is a folder.
        """
        if path.is_dir():
            raise FileOpError("it is a folder; delete it with "
                              "### This is a folder deletion:<folder>")
        if not path.exists():
            raise FileOpError("the file does not exist, so there is nothing to delete")
        self._history_note("before_change", path)
        path.unlink()
        self._history_note("after_change", path)
        print(f"[Agent] Deleted {path}")
        return path

    def _delete_folder(self, rel: str, root: Path) -> list[Path]:
        """
        Inputs: rel (str) - the folder as the LLM wrote it; root (Path) -
        resolved target_folder.
        Output: list[Path] - every file that was inside the folder (now
        deleted), or [path] for an empty folder. The folder must exist and
        must not be the project folder; every file in it must pass
        _file_op_target (not protected, not ignored / outside the Include
        list), else NOTHING is deleted. Each file's content is recorded in
        the session's file history first, so it can be restored. Raises
        FileOpError (or ValueError for a path outside the folder).
        """
        path = self._file_op_target(rel, root)
        base = Path(root).resolve()
        if path.resolve() == base:
            raise FileOpError("it is the project folder itself")
        if path.is_file():
            raise FileOpError("it is a file; delete it with "
                              "### This is a file deletion:<file>")
        if not path.is_dir():
            raise FileOpError("the folder does not exist, so there is nothing to delete")
        files = sorted(p for p in path.rglob("*") if p.is_file() or p.is_symlink())
        hidden = []
        for f in files:
            try:
                self._file_op_target(f.resolve().relative_to(base).as_posix(), root)
            except ValueError:
                hidden.append(f.relative_to(path).as_posix())
        if hidden:
            shown = ", ".join(hidden[:5]) + (" ..." if len(hidden) > 5 else "")
            raise FileOpError(
                f"it holds {len(hidden)} file(s) that are protected or not shared "
                f"with you ({shown}); delete the files you can see one by one instead")
        for f in files:
            self._history_note("before_change", f)
        shutil.rmtree(path)
        for f in files:
            self._history_note("after_change", f)
        print(f"[Agent] Deleted folder {path} ({len(files)} file(s))")
        return files or [path]

    def _move_file(self, src: Path, dst: Path, dst_rel: str) -> list[Path]:
        """
        Inputs: src, dst (Path) - resolved old and new path; dst_rel (str) -
        the new path as the LLM wrote it.
        Output: list[Path] - [dst] after the move (missing folders created);
        [] when src is gone but dst exists (the move was already done; dst_rel
        goes to self.unchanged_paths). Both paths are recorded in the file
        history. Raises FileOpError when the paths are the same, src is a
        folder or missing, or dst already exists (never overwritten).
        """
        if src == dst:
            raise FileOpError("the old and the new path are the same")
        if src.is_dir():
            raise FileOpError("it is a folder; only files can be moved")
        if not src.exists():
            if dst.is_file():
                print(f"[Parser] {dst.name}: already moved.")
                self.unchanged_paths.append(dst_rel)
                return []
            raise FileOpError("the old file does not exist, so nothing was moved")
        if dst.exists():
            raise FileOpError("the new path already exists and is never overwritten; "
                              "delete it first or choose another name")
        dst.parent.mkdir(parents=True, exist_ok=True)
        self._history_note("before_change", src)
        self._history_note("before_change", dst)
        shutil.move(str(src), str(dst))
        self._history_note("after_change", src)
        self._history_note("after_change", dst)
        print(f"[Agent] Moved {src} -> {dst}")
        return [dst]

    def apply_file_ops(self, items: list[dict], root: Path) -> list[Path]:
        """
        Inputs: items (list[dict]) - output of parse_code_reply(); only kinds
        "delete", "delete_folder", "move" and "file_op_error" are used; root (Path) - resolved
        target_folder.
        Output: list[Path] - every deleted path and every new path of a moved
        file, in reply order (a deleted path no longer exists; it is listed
        so a reply that only deletes still counts as a change). An operation
        that is refused (malformed line, missing file, protected or ignored
        path, a move onto an existing file, a path outside the folder) is
        recorded in self.apply_errors; the others are still done. Does not
        reset apply_errors / unchanged_paths (apply_code_items does).
        """
        if not hasattr(self, "apply_errors"):
            self.apply_errors = []
        if not hasattr(self, "unchanged_paths"):
            self.unchanged_paths = []
        done: list[Path] = []
        for it in items:
            kind = it.get("kind")
            if kind == "file_op_error":
                self._apply_error(it["line"], f"{it['reason']}; nothing was done for it.")
                continue
            if kind in ("delete", "delete_folder"):
                label = it["path"]
            elif kind == "move":
                label = f"{it['src']} -> {it['dst']}"
            else:
                continue
            try:
                if kind == "delete":
                    done.append(self._delete_file(self._file_op_target(it["path"], root)))
                elif kind == "delete_folder":
                    done += self._delete_folder(it["path"], root)
                else:
                    done += self._move_file(self._file_op_target(it["src"], root),
                                            self._file_op_target(it["dst"], root), it["dst"])
            except (ValueError, OSError) as e:          # FileOpError is a ValueError
                verb = "moved" if kind == "move" else "deleted"
                self._apply_error(label, f"NOT {verb}: {e}")
        return done

    def replace_line_ranges(
        self,
        old_lines: list[str],
        sections: list[dict],
        label: str = "",
    ) -> list[str]:
        """
        Inputs: old_lines (list[str]); sections (list[dict]) with 1-based
        inclusive "start"/"end" and "body"; label (str) for log messages.
        Output: list[str] - new lines. Applied bottom-up; out-of-range and
        overlapping sections are skipped.
        """
        new_lines = list(old_lines)
        last_start = len(old_lines) + 2
        for s in sorted(sections, key=lambda s: s["start"], reverse=True):
            start, end = s["start"], s["end"]
            if start > len(old_lines) + 1 or end > len(old_lines):
                print(f"[Parser] {label}: range {start}-{end} is outside the file. Skipping.")
                continue
            if end >= last_start:
                print(f"[Parser] {label}: range {start}-{end} overlaps another section. Skipping.")
                continue
            new_lines[start - 1:end] = self.as_lines(s["body"])
            last_start = start
        return new_lines

    def write_lines(self, path: Path, lines: list[str]) -> Path:
        """
        Inputs: path (Path) - a project file; lines (list[str]) - its complete new
        content.
        Output: Path - path, written now (missing folders created). The content
        before and after goes into the session's file history at once (the round's
        group: log/<time>/file_history/rounds/<id>/ and index.json), so the log
        always matches the file on disk.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        self._history_note("before_change", path)
        path.write_text("".join(lines), encoding="utf-8")
        self._history_note("after_change", path)
        print(f"[Parser] Updated '{path}'.")
        return path

    def write_with_diff(self, path: Path, old_lines: list[str], new_lines: list[str]) -> str:
        """
        Inputs: path (Path); old_lines (list[str]) - not used any more; new_lines
        (list[str]) - the file's complete new content.
        Output: str - the path written. The old name of write_lines, kept for code
        that still calls it: no diff file is written any more (the full copies of
        every round are in the file history).
        """
        return str(self.write_lines(path, new_lines))

    # ------------------------------------------------------------------
    # Extra-file / external-action / finish protocol
    # ------------------------------------------------------------------
    @classmethod
    def control_match(cls, regex: re.Pattern, text: str) -> re.Match | None:
        """
        Inputs: regex (re.Pattern) - EXTRA_SCRIPT_RE, EXTERNAL_ACTION_RE,
        FINISHED_RE or a table-query regex; text (str) - raw LLM reply.
        Output: re.Match|None - the control line. With code windows it must be
        the first line of the FIRST window (blank lines skipped; the task
        checklist window does not count); "spec" is the rest of that window.
        When no window writes a file (none holds a code / test / image
        header or a file deletion / move), the first window that opens with the control line counts
        too - e.g. a plan or a checklist the parser does not recognise, put
        before the request. Without windows it must start a line and come
        before any code/test header. Anything inside a file's content is
        therefore never a control reply.
        """
        text = cls.split_checklist(text)[0]
        windows = cls.extract_windows(text)
        if windows:
            first = regex.match(cls.LEADING_BLANK_LINES_RE.sub("", windows[0]))
            if first or any(cls.ANY_HEADER_RE.search(w) or parse_image_window(w)
                            or parse_file_op_window(w) for w in windows):
                return first
            for window in windows[1:]:
                m = regex.match(cls.LEADING_BLANK_LINES_RE.sub("", window))
                if m:
                    return m
            return None

        m = regex.search(text)
        if not m:
            return None
        if cls.ANY_HEADER_RE.search(text, 0, m.start()):
            return None
        return m

    @classmethod
    def control_window(cls, window: str) -> str | None:
        """
        Inputs: window (str) - the content of one code window.
        Output: str|None - "extra file needed", "external action needed",
        "table query" or "task finished" when the window opens with that control line (blank
        lines skipped), else None. Used to recognise a control window that
        is NOT the reply's first window: it is ignored rather than taken for
        a code window without a header.
        """
        window = cls.LEADING_BLANK_LINES_RE.sub("", window)
        for kind, regex in (("extra file needed", cls.EXTRA_SCRIPT_RE),
                            ("external action needed", cls.EXTERNAL_ACTION_RE),
                            ("table query", cls.TABLE_SQL_RE),
                            ("csv-style query", cls.TABLE_QUERY_RE),
                            ("task finished", cls.FINISHED_RE)):
            if regex.match(window):
                return kind
        return None

    @classmethod
    def extra_request_lines(cls, text: str) -> list[str]:
        """
        Inputs: text (str) - the request window, from its first
        "### extra file needed:" line on.
        Output: list[str] - one spec per "### extra file needed:" line (the text
        after the colon), in order. A non-blank line without the prefix is
        appended to the spec before it (a list the LLM wrapped onto the next
        line); blank lines are ignored.
        """
        specs: list[str] = []
        for line in text.splitlines():
            m = cls.EXTRA_LINE_RE.match(line)
            if m:
                specs.append(m.group("spec").strip())
            elif line.strip() and specs:
                specs[-1] += " " + line.strip()
        return specs

    @classmethod
    def _request_head(cls, spec: str) -> re.Match | None:
        """
        Inputs: spec (str) - one request line after "### extra file needed:".
        Output: re.Match|None - EXTRA_HEAD_RE match of the line's first word
        when it names a file: it has a "." or a "/" (any extension: .md, .txt,
        .yml, ...) or is one of EXTENSIONLESS_FILES (Makefile, ...); else None.
        """
        m = cls.EXTRA_HEAD_RE.match(spec)
        if not m:
            return None
        path = m.group("path").rstrip(".")
        if "." in path or "/" in path.replace("\\", "/") or path in cls.EXTENSIONLESS_FILES:
            return m
        return None

    @classmethod
    def _add_extra_spec(cls, spec: str, request: dict[str, list[list[str]]]) -> None:
        """
        Inputs: spec (str) - one request line after "### I need:" (or the old
        "### extra file needed:"), e.g. "file content: utils/helpers.py: [class,
        Parser][function, parse], [function, helper]"; request (dict) - updated in place.
        Output: None. Adds what spec asks for to request: {file: [path, ...]} where a
        path is a list of titles outermost first ("[class, Parser]", "[function,
        parse]"), ["all"] or ["hierarchy"]. "### I need:" items (NEED_ITEM_RE):
        "file hierarchy: f" -> [["hierarchy"]]; "file content: f" -> [["all"]];
        "file content: f: [..]" -> those parts; "folder hierarchy", "session task",
        "current task list" -> the keys NEED_FOLDER / NEED_TASK / NEED_TASK_LIST with
        []. A line naming only a file (the old form): no brackets = [] (its
        hierarchy when it is long, else the whole file). The file is the line's first
        word whatever its extension (see _request_head). A legacy line naming several
        files ("a.py, b.py") adds each later word that has a "/" or ends in one of
        REQUEST_FILE_EXTS.
        """
        item = cls.NEED_ITEM_RE.match(spec)
        if item:
            kind = " ".join(item.group("kind").lower().split())
            if kind in cls.NEED_SPECIAL:
                request.setdefault(cls.NEED_SPECIAL[kind], [])
                return
            asked: dict[str, list[list[str]]] = {}
            cls._add_extra_spec(item.group("rest").strip(), asked)
            for name, paths in asked.items():
                if kind == "file hierarchy":
                    paths = [["hierarchy"]]
                elif kind == "file summary":
                    paths = [["summary"]]
                elif not paths:
                    paths = [["all"]]
                request.setdefault(name, []).extend(paths)
            return

        current = None
        last_end = 0
        head = cls._request_head(spec)
        if head:
            current = head.group("path").rstrip(".")
            request.setdefault(current, [])
            last_end = head.end()

        for t in cls.EXTRA_TOKEN_RE.finditer(spec, last_end):
            tok, gap = t.group(0), spec[last_end:t.start()]
            last_end = t.end()

            if not tok.startswith("["):
                name = tok.strip("'\"`")
                if (Path(name).suffix.lower() in cls.REQUEST_FILE_EXTS
                        or "/" in name.replace("\\", "/")):
                    current = name
                    request.setdefault(current, [])
                continue

            if current is None:
                continue
            parts = [p.strip().strip("'\"`") for p in tok[1:-1].split(",") if p.strip()]
            if not parts:
                continue
            title = parts[0].lower() if len(parts) == 1 else f"[{parts[0]}, {parts[1]}]"

            paths = request[current]
            if not paths or re.search(r"[,;]", gap):
                paths.append([])
            paths[-1].append(title)

    @classmethod
    def parse_extra_file_request(cls, response_text: str) -> dict[str, list[list[str]]]:
        """
        Inputs: response_text (str) - reply whose first window starts with
        "### I need: ..." (or the old "### extra file needed: ..."), one item per line:
            ### I need: folder hierarchy
            ### I need: file hierarchy: utils/helpers.py
            ### I need: file content: utils/helpers.py: [class, Parser][function, parse]
            ### I need: file content: main.py
            ### I need: session task
            ### I need: current task list
        Output: dict[str, list[list[str]]] - {file: [path, ...]}; a path is a
        list of titles outermost first, e.g. ["[class, Parser]", "[function, parse]"],
        ["all"] or ["hierarchy"]; an empty list (old form, no brackets) means
        "hierarchy when long". The non-file items are the keys NEED_FOLDER,
        NEED_TASK and NEED_TASK_LIST (see _add_extra_spec). {} if not a request
        (see control_match: the words inside a file the LLM writes are ignored).
        Each line is parsed on its own, so one file's titles never leak into
        the next; any file type can be asked for (the first word of a line is
        the file); the old one-line form "a.py, b.py" is still accepted.
        """
        m = cls.control_match(cls.EXTRA_SCRIPT_RE, response_text)
        if not m:
            return {}

        request: dict[str, list[list[str]]] = {}
        for spec in cls.extra_request_lines(m.group(0)):
            cls._add_extra_spec(spec, request)
        return request

    @staticmethod
    def request_symbols(paths: list[list[str]]) -> list[str]:
        """
        Inputs: paths (list[list[str]]) - one file's parts from parse_extra_file_request().
        Output: list[str] - dotted names ("Parser.parse") used to check the file
        defines them; "all" entries are skipped.
        """
        out = []
        for p in paths:
            if p == ["all"]:
                continue
            names = [t[1:-1].split(",", 1)[1].strip() for t in p if t.startswith("[") and "," in t]
            if names:
                out.append(".".join(names))
        return out

    @classmethod
    def parse_external_action(cls, spec: str) -> tuple[str, str]:
        """
        Inputs: spec (str) - text after "### external action needed:".
        Output: (problem, action); if labels are missing, (whole text, "").
        """
        spec = cls.strip_code_fences(spec)
        m = re.search(
            r"Problem:\s*(?P<problem>.*?)\s*Action:\s*(?P<action>.*)",
            spec, flags=re.IGNORECASE | re.DOTALL,
        )
        if not m:
            return spec.strip(), ""
        return m.group("problem").strip(), m.group("action").strip()

    @classmethod
    def parse_external_request(cls, response_text: str) -> tuple[str, str] | None:
        """
        Inputs: response_text (str) - raw LLM reply.
        Output: (problem, action) if the reply is an external-action request
        (see control_match), else None.
        """
        m = cls.control_match(cls.EXTERNAL_ACTION_RE, response_text)
        return cls.parse_external_action(m.group("spec")) if m else None

    @classmethod
    def parse_table_query(cls, response_text: str) -> dict | None:
        """
        Inputs: response_text (str) - raw LLM reply.
        Output: dict | None - {"lang": "sql" | "python", "file": the header
        line's text after the colon (the file(s) queried; may be ""), "code": the
        SQL statement / Python code below it} when the reply is a table query
        (TABLE_SQL_RE) or a csv-style query (TABLE_QUERY_RE, lang "python": refused
        by the caller, never run); it must open the
        reply's first window (see control_match). None otherwise, or without code.
        For SQL, text on the header line after the file names is not taken as SQL;
        a query written all on the header line ("... query: SELECT ...") is.
        """
        for lang, regex in (("sql", cls.TABLE_SQL_RE), ("python", cls.TABLE_QUERY_RE)):
            m = cls.control_match(regex, response_text)
            if not m:
                continue
            head, _, code = m.group("spec").partition("\n")
            code = cls.strip_code_fences(code).strip("\n")
            if lang == "sql" and not code.strip() and re.match(
                    r"\s*(select|with|from|describe|summarize)\b", head, re.I):
                head, code = "", head        # the whole query on the header line
            if not code.strip():
                return None
            return {"lang": lang, "file": head.strip().strip("`'\""), "code": code + "\n"}
        return None

    def _missing_symbols(self, path: Path, symbols: list[str]) -> list[str]:
        """
        Inputs: path (Path); symbols (list[str]).
        Output: list[str] - symbols not defined in the file ([] if unverifiable).
        """
        return self.script_helper.missing_symbols(path, symbols)

    def search_local_files(
        self,
        request: dict[str, list[str]],
        search_root: str | Path = ".",
    ) -> tuple[dict[str, Path], dict[str, str]]:
        """
        Inputs: request (dict) - from parse_extra_file_request(); search_root (str|Path).
        Output: (found, missing) = ({name: Path}, {name: reason}). Candidates match
        by path suffix or bare name; the one defining most requested symbols wins.
        Folders in SEARCH_SKIP_DIRS are not searched. When the host has an
        Ignore list (self.context_exclude, set by bot.run(exclude=...)) or an
        Include list (self.context_include, set by bot.run(include=...)),
        files ignored, or outside the Include list (relative to search_root),
        are never sent: a request only they match gets IGNORED_FILE_NOTE as its
        reason, so the LLM is not told to create the file.
        """
        root = Path(search_root).resolve()
        ignore = getattr(self, "context_exclude", None)
        include = getattr(self, "context_include", None)
        rules = (IgnoreRules(ignore or (), include=include or ())
                 if ignore is not None or include else None)
        all_files: list[Path] = []
        ignored: list[Path] = []

        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in self.SEARCH_SKIP_DIRS]
            for fname in filenames:
                p = Path(dirpath) / fname
                if rules is not None and not rules.selects(p.relative_to(root)):
                    ignored.append(p)
                else:
                    all_files.append(p)

        found: dict[str, Path] = {}
        missing: dict[str, str] = {}

        def matching(files: list[Path], norm: str) -> list[Path]:
            """
            Inputs: files (list[Path]); norm (str) - requested name, "/"-separated.
            Output: list[Path] - files ending in that path or named so; when
            none and the name has no extension, files ending in name + a
            known source extension.
            """
            hits = [p for p in files if p.as_posix().endswith("/" + norm) or p.name == norm]
            if not hits and "." not in Path(norm).name:
                exts = self.script_helper.known_extensions()
                hits = [p for p in files
                        if any(p.as_posix().endswith("/" + norm + e) for e in exts)]
            return hits

        for name, paths in request.items():
            symbols = self.request_symbols(paths)
            norm = name.replace("\\", "/")
            candidates = matching(all_files, norm)

            if not candidates:
                missing[name] = (self.IGNORED_FILE_NOTE if matching(ignored, norm)
                                 else "file not found")
                continue

            def rank(p: Path):
                """Inputs: p (Path). Output: (missing-symbol count, depth) sort key."""
                return (len(self._missing_symbols(p, symbols)),
                        len(p.relative_to(root).parts))

            best = min(candidates, key=rank)
            absent = self._missing_symbols(best, symbols)
            if absent:
                missing[name] = f"found {best} but it does not define: {', '.join(absent)}"
                continue
            found[name] = best

        return found, missing

    # ------------------------------------------------------------------
    # Hierarchy-located code edits
    # ------------------------------------------------------------------
    @staticmethod
    def parse_hierarchy(text: str) -> list[str]:
        """
        Inputs: text (str) - e.g. "[[class, Parser], [function, run]]" or "[[imports]]".
        Output: list[str] - tree titles as the structure tree writes them
        ("[class, Parser]", "[function, run]"); a bare word stays bare
        ("imports", "main"); "[]" gives [].
        """
        return [
            f"[{a.strip()}, {b.strip()}]" if b.strip() else a.strip()
            for a, b in re.findall(
                r"\[\s*([^\[\],]+?)\s*(?:,\s*([^\[\]]*?))?\s*\]", text
            )
        ]

    def _parse_block(self, m: re.Match, body: str, framed: bool) -> dict | None:
        """
        Inputs: m (re.Match) - a HEADER_RE match; body (str) - text under it;
        framed (bool) - the block came from its own code window (fence lines
        in the body are content).
        Output: dict|None - one parse_code_reply() item, or None (with a
        message) for a malformed header. A test header "path%%N" (N a number)
        asks to rewrite test #N ("replaces": N); any other "%%" part is the
        legacy expected value.
        """
        op = m.group(1).lower().split()[0]        # modified/added/deleted/newfile/test
        spec = m.group(2).strip()

        if op == "test":
            path, sep, legacy = spec.partition("%%")
            path = path.strip()
            if not path:
                print(f"[Agent] Malformed test header: {spec!r}")
                return None
            legacy = legacy.strip().rstrip(",")
            num = legacy.lstrip("#").strip()
            replaces = int(num) if sep and num.isdigit() else None
            code = self.clean_code_body(body, keep_fences=framed) if body.strip() else ""
            return {"kind": "test", "path": path, "body": code, "replaces": replaces,
                    "expected": legacy if sep and replaces is None else None}

        if "'''" in spec:       # README on the header line
            spec, body = self.split_header_spec(spec, body)

        path, _, rest = spec.partition("%%%")
        path, rest = path.strip(), rest.strip()
        if not path:
            print(f"[Agent] Malformed {op} header: {spec!r}")
            return None

        hier = None
        if op != "newfile" and rest:
            if not rest.startswith("["):
                print(f"[Agent] Malformed {op} header (bad hierarchy): {spec!r}")
                return None
            hier = self.parse_hierarchy(rest)

        if op == "deleted" and not hier:
            print(f"[Agent] Deleted header needs a hierarchy path: {spec!r}")
            return None

        return {
            "kind": "code", "op": op, "path": path, "hier": hier,
            "body": "" if op == "deleted" else self.clean_code_body(body, keep_fences=framed),
        }

    @classmethod
    def parse_test_removed(cls, window: str) -> dict | None:
        """
        Inputs: window (str) - the content of one code window.
        Output: dict|None - {"kind": "test_removed", "id": int, "reason": str}
        when the window's first line is "### Test removed:N" (the rest of the
        window is the reason), else None.
        """
        lines = window.strip("\r\n").splitlines()
        first = next((i for i, l in enumerate(lines) if l.strip()), None)
        if first is None:
            return None
        m = cls.TEST_REMOVED_RE.match(lines[first])
        if not m:
            return None
        return {"kind": "test_removed", "id": int(m.group("id")),
                "reason": "\n".join(lines[first + 1:]).strip()}

    def parse_code_reply(self, text: str) -> list[dict]:
        """
        Inputs: text (str) - LLM reply following a code agent prompt.
        Output: list[dict] in reply order:
          {"kind": "code", "op": "modified"|"added"|"deleted"|"newfile",
           "path", "hier": list[str]|None, "body"}
              hier None = whole file (modified/newfile) or end of file (added);
              hier [] = end of file (added).
          {"kind": "test", "path", "body", "replaces", "expected"}
              body = the test program ("" for a legacy header-only test),
              replaces = id of the test it rewrites or None,
              expected = the legacy `%%` value or None.
          {"kind": "test_removed", "id", "reason"}
          {"kind": "image", "path", "body"}
              body = the [r,g,b] matrix text (local/image_protocol.py); only
              from a window of its own ("### This is a new img file:path").
          {"kind": "delete", "path"} / {"kind": "move", "src", "dst"} /
          {"kind": "file_op_error", "line", "reason"}
              from a window of file-operation lines (local/file_ops_protocol.py).
        The task-checklist window is removed first (it is not code). Each code
        window is parsed on its own: its first header opens the part and the
        window's end closes it, so content can never leak into the next part.
        A window holding several real headers (the old one-window style) is
        split at them. A reply without fences is parsed as one legacy window.
        Header-looking lines whose path is not a real path (is_real_header)
        stay content. A control window (### extra file needed / external
        action needed / task finished) among code windows is ignored: a
        control reply counts only as the reply's first window (control_match),
        and those never get here.
        Side effect: self.skipped_windows = [(first line, reason)] for every
        window that was skipped because it has no recognised header, and for
        every header that is malformed; the other windows are still parsed.
        """
        self.skipped_windows: list[tuple[str, str]] = []
        text = self.split_checklist(text)[0]
        windows = self.extract_windows(text)
        framed = bool(windows)
        items = []
        for window in (windows or [text]):
            if framed:
                kind = self.control_window(window)
                if kind:
                    print(f"[Agent] Ignored a '### {kind}' window among code windows "
                          "(a control reply must be the whole reply).")
                    continue
                removed = self.parse_test_removed(window)
                if removed:
                    items.append(removed)
                    continue
                image = parse_image_window(window)
                if image:
                    items.append(image)
                    continue
                ops = parse_file_op_window(window)
                if ops is not None:
                    items.extend(ops)
                    continue
            blocks = self.split_blocks(window, self.HEADER_RE, keep=self.is_real_header)
            if framed and not blocks and window.strip():
                first = window.strip().splitlines()[0][:120]
                print(f"[Agent] Code window without a header skipped: {first!r}")
                self.skipped_windows.append(
                    (first, "its first line is not a header the parser recognizes\n"
                     + header_format()))
            if framed and len(blocks) > 1:
                print(f"[Agent] One code window holds {len(blocks)} headers; "
                      f"splitting it (one part per window is expected).")
            for m, body in blocks:
                item = self._parse_block(m, body, framed)
                if item is not None:
                    items.append(item)
                else:
                    self.skipped_windows.append(
                        (m.group(0).strip()[:120],
                         "its header is malformed (bad path or %%%[[kind, name], ...] list)\n"
                         + header_format(m.group(1))))
        return items

    def skipped_window_errors(self, tail: str) -> list[tuple[str, str]]:
        """
        Inputs: tail (str) - what the LLM should do now, e.g. "Resend only this part,
        with its header in the format below.".
        Output: list[tuple[str, str]] - one ("", message) per window the last
        parse_code_reply skipped: "window: <first line> can't be applied (<why>), so it
        was skipped; <tail>", then the header format(s) with an example each that the
        skip reason carries (header_format, after its first line).
        """
        out = []
        for line, reason in getattr(self, "skipped_windows", []):
            why, _, formats = reason.partition("\n")
            out.append(("", f"window: {line} can't be applied ({why}), so it was skipped; "
                            f"{tail}" + (f"\n{formats}" if formats else "")))
        return out

    def format_problem(self, text: str) -> str:
        """
        Inputs: text (str) - raw LLM reply.
        Output: str - "" when at least part of the reply can be used: no code
        windows (legacy reply, or only the task checklist), a control reply,
        or at least one window holding a real header (or a "### Test removed"
        or "### This is a new img file" window, or a file deletion / move
        window). Single bad windows are not a
        reason to reject the reply:
        parse_code_reply skips them and lists them in self.skipped_windows,
        and the pipeline reports them back per window. Only when EVERY code
        window lacks a header (nothing could be applied) is a correction
        prompt returned, to send back instead of applying the reply.
        Control windows among code windows are ignored either way.
        """
        text = self.split_checklist(text)[0]
        windows = self.extract_windows(text)
        if not windows:
            return ""
        if any(self.control_match(rx, text) for rx in
               (self.EXTRA_SCRIPT_RE, self.EXTERNAL_ACTION_RE, self.TABLE_SQL_RE,
                self.TABLE_QUERY_RE, self.FINISHED_RE)):
            return ""

        candidates, bad = 0, []
        for n, window in enumerate(windows, 1):
            if not window.strip() or self.control_window(window):
                continue
            candidates += 1
            if (not self.parse_test_removed(window)
                    and not parse_image_window(window)
                    and parse_file_op_window(window) is None
                    and not self.split_blocks(window, self.HEADER_RE,
                                              keep=self.is_real_header)):
                first = window.strip().splitlines()[0][:60]
                bad.append(f"code window {n} (it starts with {first!r})")
        if not bad or len(bad) < candidates:
            return ""
        return FORMAT_FIX_PROMPT.format(problems=", ".join(bad))

    def locate_node(self, path: Path, lines: list[str], hier: list[str]) -> dict | None:
        """
        Inputs: path (Path) - file being edited (its extension picks the
        language helper); lines (list[str]); hier (list[str]) from
        parse_hierarchy().
        Output: dict|None - node with 1-based inclusive "start"/"end" (and
        "special" for pseudo nodes). [] is the whole file. [[start]] is the place
        right before the file's first declaration (start_node), the same in every
        language. Another lone bare word ([[imports]], [[main]]) is tried as the
        language's own pseudo node first; otherwise the titles are matched against
        the structure tree. None if not found.
        """
        if not hier:
            return {"start": 1, "end": len(lines), "level": -1}
        try:
            helper = self.script_helper.helper_for(path)
            script = "".join(lines)
            if len(hier) == 1 and hier[0].strip().lower() == "start":
                return self.start_node(
                    lines, helper.build_cascade_structure(script, return_type="nested"))
            if len(hier) == 1 and not hier[0].startswith("["):
                special = helper.special_node(hier[0].lower(), script)
                if special:
                    return special
            tree = helper.build_cascade_structure(script, return_type="nested")
            return helper.find_node(tree, hier)
        except Exception as e:
            print(f"[Agent] Cannot build the hierarchy of {path.name}: {e}")
            return None

    @staticmethod
    def start_node(lines: list[str], tree: dict) -> dict:
        """
        Inputs: lines (list[str]) - the file; tree (dict) - its structure tree
        (build_cascade_structure(..., "nested")).
        Output: dict - the START SECTION [[start]] {"start": 1, "end": N, "level": 0,
        "special": "start"}, the same in every language: lines 1..N, everything before
        the file's first top-level declaration (class, function, ...; its leading
        comments and decorators count as part of it) - module docstring, imports,
        constants - without the blank lines that keep it apart from the declaration.
        A modified part replaces it whole, a deleted part removes it, an added part
        goes after line N. A file without declarations: the whole content; an empty
        file (or one that starts with a declaration): N = 0, so a modified or added
        part is put at the very top.
        """
        firsts = [c["start"] for c in tree.get("children", []) if c.get("start")]
        end = min(min(firsts) - 1, len(lines)) if firsts else len(lines)
        while end > 0 and not lines[end - 1].strip():
            end -= 1
        return {"start": 1, "end": end, "level": 0, "special": "start"}

    INDENT_RE = re.compile(r"[ \t]*")

    @classmethod
    def _lead(cls, line: str) -> str:
        """Inputs: line (str). Output: str - its leading spaces/tabs."""
        return cls.INDENT_RE.match(line).group(0)

    # Languages where nesting IS indentation: the indent of a part follows from
    # its %%% hierarchy depth. Elsewhere (C++ namespaces, Go methods, C# file-scoped
    # namespaces...) depth and indent differ, so the node's own line is used.
    INDENT_BY_HIERARCHY_EXTS = (".py", ".pyw", ".pyi", ".gd")

    @classmethod
    def indent_unit(cls, lines: list[str]) -> str:
        """
        Inputs: lines (list[str]) - the file.
        Output: str - one indent level of the file: "\t" if block lines are
        indented with tabs, else the most common step (in spaces) from a line
        ending in ":" or "{" to the next non-blank line; "    " if none is found.
        """
        steps: dict[str, int] = {}
        code = [l for l in lines if l.strip()]
        for cur, nxt in zip(code, code[1:]):
            if not cur.rstrip().endswith((":", "{")):
                continue
            a, b = cls._lead(cur), cls._lead(nxt)
            if len(b) > len(a) and b.startswith(a):
                step = b[len(a):]
                steps[step] = steps.get(step, 0) + 1
        if not steps:
            return "    "
        step = max(steps, key=steps.get)
        return "\t" if "\t" in step else step

    @classmethod
    def target_indent(cls, lines: list[str], node: dict,
                      hier: list[str] | None = None, path: Path | None = None) -> str:
        """
        Inputs: lines (list[str]) - the file; node (dict) from locate_node();
        hier (list[str]|None) - the header's %%% path, e.g. ["[class, A]",
        "[function, run]"]; path (Path|None) - the file (its extension decides).
        Output: str - the indent the new code must have. For INDENT_BY_HIERARCHY_EXTS
        it is decided by the hierarchy: (number of [kind, name] levels - 1) x the
        file's indent_unit, so [[class, A], [function, run]] gets one level and a
        top-level part none; a modified and an added part at the same path get the
        same indent. Pseudo nodes ([[imports]], [[main]]) and the end of file get "".
        Other file types (or no hierarchy given): the indent of the node's first
        non-blank line.
        """
        if node.get("level", 0) == -1 or node.get("special") or node["end"] < 1:
            return ""
        if (hier and path is not None
                and path.suffix.lower() in cls.INDENT_BY_HIERARCHY_EXTS):
            depth = sum(1 for h in hier if h.startswith("["))
            return cls.indent_unit(lines) * max(depth - 1, 0)
        for line in lines[max(node["start"], 1) - 1:node["end"]]:
            if line.strip():
                return cls._lead(line)
        return ""

    @classmethod
    def reindent_body(cls, body: str, target: str) -> str:
        """
        Inputs: body (str) - code from the LLM; target (str) - indent wanted for it.
        Output: str - body shifted so its first non-blank line has `target` indent,
        relative indentation kept. Lines indented less than that first line (e.g. the
        content of a multi-line string) are left untouched; blank lines become empty.
        If the file indents with tabs and the body only with spaces, the body's
        relative indent is converted to tabs (unit = smallest relative step).
        """
        lines = body.splitlines(keepends=True)
        code = [l for l in lines if l.strip()]
        if not code:
            return body
        base = cls._lead(code[0])
        if base == target:
            return body

        use_tabs = "\t" in target and not any("\t" in cls._lead(l) for l in code)
        unit = 4
        if use_tabs:
            steps = [len(cls._lead(l)) - len(base) for l in code
                     if cls._lead(l).startswith(base)]
            unit = min([s for s in steps if s > 0], default=4)

        out = []
        for line in lines:
            if not line.strip():
                out.append(line.lstrip(" \t"))
                continue
            lead = cls._lead(line)
            if not lead.startswith(base):          # less indented: leave as is
                out.append(line)
                continue
            extra = lead[len(base):]
            if use_tabs:
                n, r = divmod(len(extra), unit)
                extra = "\t" * n + " " * r
            out.append(target + extra + line[len(lead):])
        return "".join(out)

    def apply_code_edit(self, lines: list[str], op: str, node: dict, body: str,
                        reindent: bool = True, hier: list[str] | None = None,
                        path: Path | None = None) -> list[str]:
        """
        Inputs: lines (list[str]); op ("modified"|"added"|"deleted");
        node (dict) from locate_node(); body (str) - the new code;
        reindent (bool) - shift body to the indent target_indent() decides;
        hier (list[str]|None), path (Path|None) - the part's %%% path and file, so
        the indent can follow the hierarchy (see target_indent).
        Output: list[str] - new lines. modified replaces the node's lines,
        deleted removes them, added inserts after the node's last line at the
        same level (separated by a blank line, except after imports).
        """
        new = list(lines)
        start, end = node["start"], node["end"]

        if op == "deleted":
            del new[start - 1:end]
            return new

        if reindent:
            body = self.reindent_body(body, self.target_indent(lines, node, hier, path))
        block = self.as_lines(body)

        if op == "modified":
            if (node.get("special") == "start" and end < len(new) and new[end].strip()
                    and block and block[-1].strip()):
                block = block + ["\n"]      # keep the start section apart from what follows
            new[start - 1:end] = block
            return new

        # added: insert after `end`
        if end > 0 and end <= len(new) and not new[end - 1].endswith("\n"):
            new[end - 1] += "\n"
        special = node.get("special")
        if special == "start":
            # right under the code above the first declaration (imports ...), with no
            # blank line before it; a blank line after it when a declaration follows
            # at once
            if end < len(new) and new[end].strip():
                block = block + ["\n"]
        elif special != "imports":
            if end > 0 and end <= len(new) and new[end - 1].strip():
                block = ["\n"] + block
            if end < len(new) and new[end].strip():
                block = block + ["\n"]
        new[end:end] = block
        return new

    # ------------------------------------------------------------------
    # Syntax guard
    # ------------------------------------------------------------------
    @staticmethod
    def _syntax_report(text: str, lineno: int | None, message: str) -> str:
        """
        Inputs: text (str) - the file content that does not parse; lineno
        (int|None) - 1-based line of the error; message (str).
        Output: str - the message plus the numbered lines around the error,
        the error line marked with ">".
        """
        lines = text.splitlines()
        n = max(1, min(lineno or 1, len(lines) or 1))
        lo, hi = max(1, n - 3), min(len(lines), n + 2)
        snippet = "\n".join(f"{'>' if i == n else ' '}{i:5} | {lines[i - 1]}"
                            for i in range(lo, hi + 1))
        return f"{message}\n{snippet}" if snippet else message

    @staticmethod
    def _first_error_node(root):
        """
        Inputs: root (tree-sitter Node) - a tree whose has_error is True.
        Output: Node|None - the first ERROR or missing node in source order.
        """
        stack = [root]
        while stack:
            node = stack.pop()
            if node.type == "ERROR" or node.is_missing:
                return node
            stack.extend(c for c in reversed(node.children)
                         if c.has_error or c.is_missing)
        return None

    def syntax_error(self, path: Path, text: str) -> str | None:
        """
        Inputs: path (Path) - the file (its extension picks the checker);
        text (str) - its would-be content.
        Output: str|None - a report (message + numbered lines) when the text
        does not parse; None when it parses or there is no checker for the
        file type (or the grammar package is not installed).
        """
        if path.suffix.lower() in self.PYTHON_EXTS:
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    compile(text, path.name, "exec", dont_inherit=True)
                return None
            except SyntaxError as e:
                return self._syntax_report(
                    text, e.lineno, f"{type(e).__name__}: {e.msg} (line {e.lineno})")
            except ValueError as e:                 # e.g. null bytes
                return f"{type(e).__name__}: {e}"

        try:
            helper = self.script_helper.helper_for(path)
            get_parser = getattr(helper, "_get_parser", None)
            if get_parser is None:
                return None
            tree = get_parser().parse(text.encode("utf-8"))
        except Exception:
            return None
        if not tree.root_node.has_error:
            return None
        bad = self._first_error_node(tree.root_node)
        line = bad.start_point[0] + 1 if bad is not None else 1
        what = (f"missing '{bad.type}'" if bad is not None and bad.is_missing
                else "syntax error")
        return self._syntax_report(text, line, f"{what} near line {line}")

    def _new_syntax_error(self, path: Path, before: list[str] | None,
                          after: list[str]) -> str | None:
        """
        Inputs: path (Path); before (list[str]|None) - the file's lines before
        the change (None for a new file); after (list[str]) - lines after it.
        Output: str|None - a report when the change makes the file stop
        parsing; None when it parses, when the file already did not parse
        before (nothing to protect), or when SYNTAX_GUARD is off.
        """
        if not self.SYNTAX_GUARD:
            return None
        problem = self.syntax_error(path, "".join(after))
        if problem is None:
            return None
        if before is not None and self.syntax_error(path, "".join(before)) is not None:
            return None
        return problem

    # ------------------------------------------------------------------
    # Applying a reply
    # ------------------------------------------------------------------
    def _apply_error(self, rel: str, message: str) -> None:
        """
        Inputs: rel (str) - file the part was for; message (str) - why it was
        not applied.
        Output: None. Records (rel, message) in self.apply_errors and prints
        its first line.
        """
        if not hasattr(self, "apply_errors"):
            self.apply_errors = []
        self.apply_errors.append((rel, message))
        print(f"[Parser] NOT applied - {rel}: {message.splitlines()[0]}")

    @staticmethod
    def _hier_text(hier: list[str] | None) -> str:
        """
        Inputs: hier (list[str]|None) - parse_hierarchy() output.
        Output: str - how the header wrote it, e.g. "%%%[[class, A], [function, f]]".
        """
        if not hier:
            return "(end of file)"
        return "%%%[" + ", ".join(h if h.startswith("[") else f"[{h}]" for h in hier) + "]"

    # A whole-file rewrite (### This is a modified code:<file> without %%%) of a file
    # with at least WHOLE_REWRITE_MIN_DECLS declarations is refused when the new text
    # drops more than WHOLE_REWRITE_MAX_LOSS of them: the LLM almost always meant to
    # change one part, and the rest of the file would be lost. A newfile header for an
    # existing file is the way to replace it on purpose.
    WHOLE_REWRITE_MIN_DECLS = 3
    WHOLE_REWRITE_MAX_LOSS = 0.5

    def _lost_declarations(self, path: Path, old: list[str],
                           new: list[str]) -> tuple[int, int, list[str]] | None:
        """
        Inputs: path (Path) - the file (its extension picks the language helper); old,
        new (list[str]) - its lines now and after a whole-file rewrite.
        Output: (kept, total, lost) when the rewrite would drop too many declarations
        (see WHOLE_REWRITE_MAX_LOSS): how many of the old ones the new text keeps, how
        many there were, and the title paths of the dropped ones; None when it is fine,
        the file has fewer than WHOLE_REWRITE_MIN_DECLS, or there is no helper for it.
        """
        try:
            helper = self.script_helper.helper_for(path)

            def titles(lines: list[str]) -> list[str]:
                """Inputs: lines (list[str]). Output: list[str] - every declaration's title path."""
                tree = helper.build_cascade_structure("".join(lines), return_type="nested")
                out: list[str] = []

                def walk(node: dict, prefix: str) -> None:
                    """Inputs: node (dict), prefix (str). Output: None; appends title paths."""
                    for child in node.get("children", []):
                        title = prefix + str(child.get("title"))
                        out.append(title)
                        walk(child, title)

                walk(tree, "")
                return out

            before, after = titles(old), set(titles(new))
        except Exception:
            return None
        if len(before) < self.WHOLE_REWRITE_MIN_DECLS:
            return None
        lost = [t for t in before if t not in after]
        if len(lost) <= len(before) * self.WHOLE_REWRITE_MAX_LOSS:
            return None
        return len(before) - len(lost), len(before), lost

    def apply_code_items(self, items: list[dict], root: Path) -> list[Path]:
        """
        Inputs: items (list[dict]) - output of parse_code_reply(); root (Path)
        - resolved target_folder (paths are resolved with self._resolve).
        Output: list[Path] - files created or changed. A whole-file section
        (newfile, or modified without hierarchy) replaces the file first (the
        last one wins); hierarchy edits then apply in reply order, each
        re-locating its node in the CURRENT text so earlier edits never
        shift later ones. Every part is written to the file the moment it
        applies (write_lines), so the file and its file history always match,
        even when a later part fails or the run stops. Test items are never
        written into the project. File deletions and moves are done FIRST,
        in reply order (apply_file_ops), so a moved file is edited under its
        new path; image items are written last (apply_image_items).
        Every part that is NOT applied - its node is not found, it targets a
        missing file, its path escapes the folder, or it would make the file
        stop parsing (SYNTAX_GUARD), or an image matrix is bad - is recorded
        in self.apply_errors as (file, reason), so the caller can tell the
        LLM. The other parts are still applied. self.apply_errors is reset on
        every call.
        self.unchanged_paths (also reset) lists the files whose parts all
        applied but left the file exactly as it was (a verbatim resend).
        """
        self.apply_errors = []
        self.unchanged_paths = []
        by_path: dict[str, list[dict]] = {}
        for it in items:
            if it["kind"] == "code":
                by_path.setdefault(it["path"], []).append(it)

        written = self.apply_file_ops(items, root)
        for rel, sections in by_path.items():
            try:
                path = self._resolve(rel, root)
            except ValueError as e:
                self._apply_error(rel, f"{e}; nothing was written for it.")
                continue

            old = (path.read_text(encoding="utf-8").splitlines(keepends=True)
                   if path.exists() else [])
            lines = list(old)
            on_disk = list(old)        # what the file holds now ([] = missing or empty)

            whole = [s for s in sections
                     if s["op"] == "newfile" or (s["op"] == "modified" and s["hier"] is None)]
            edits = [s for s in sections if s not in whole]

            if whole:
                candidate = self.as_lines(whole[-1]["body"])
                problem = self._new_syntax_error(path, old if path.exists() else None,
                                                 candidate)
                if problem:
                    self._apply_error(rel, (
                        "the complete file you sent does not parse, so this file was "
                        "NOT changed (its other parts in that reply were skipped too):\n"
                        + problem))
                    continue
                lost = (self._lost_declarations(path, old, candidate)
                        if whole[-1]["op"] == "modified" and old else None)
                if lost:
                    kept, total, gone = lost
                    shown = ", ".join(gone[:12]) + (" ..." if len(gone) > 12 else "")
                    self._apply_error(rel, (
                        f"`### This is a modified code:{rel}` without %%% REPLACES THE WHOLE "
                        f"FILE, but the text you sent keeps only {kept} of its {total} "
                        f"declarations, so it would delete: {shown}. This file was NOT "
                        "changed (its other parts in that reply were skipped too). To change "
                        "part of a file use a %%% header: %%%[[start]] for everything before "
                        "the first declaration (imports, constants), %%%[[kind, name]] for one "
                        "declaration. If you really want the file to hold only this text, send "
                        f"it again with ### This is a newfile code:{rel}.\n"
                        + header_format("modified code")))
                    continue
                lines = candidate
                if lines != on_disk:           # written at once: disk and history match
                    self.write_lines(path, lines)
                    on_disk = lines
            elif edits and not path.exists():
                self._apply_error(rel, (
                    "the file does not exist, so its modified/added/deleted parts "
                    f"were NOT applied; create it with '### This is a newfile code:{rel}'."))
                continue

            for s in edits:
                hier = s["hier"] if s["hier"] is not None else []
                label = f"{s['op']} code {self._hier_text(hier)}"
                node = self.locate_node(path, lines, hier)
                if node is None:
                    self._apply_error(rel, (
                        f"{label}: the file has no declaration at this path, so this "
                        "part was NOT applied. Copy the titles exactly from the "
                        "file's structure tree, every enclosing class included.\n"
                        + header_format(f"{s['op']} code")))
                    continue
                if s["op"] != "added" and node["start"] < 1:
                    self._apply_error(rel, (
                        f"{label}: there is no code there to "
                        f"{self.OP_VERBS.get(s['op'], s['op'])}, so this part was NOT applied.\n"
                        + header_format(f"{s['op']} code")))
                    continue
                candidate = self.apply_code_edit(lines, s["op"], node, s["body"],
                                                 hier=hier, path=path)
                problem = self._new_syntax_error(path, lines, candidate)
                if problem and s["op"] != "deleted":
                    # the re-indented part breaks the file: try the body exactly as sent
                    raw = self.apply_code_edit(lines, s["op"], node, s["body"],
                                               reindent=False)
                    if raw != candidate and self._new_syntax_error(path, lines, raw) is None:
                        candidate, problem = raw, None
                if problem:
                    self._apply_error(rel, (
                        f"{label}: this part would break the file's syntax, so it was "
                        "NOT applied (the file is unchanged by it):\n" + problem))
                    continue
                lines = candidate
                if lines != on_disk:           # each part written as soon as it applies
                    self.write_lines(path, lines)
                    on_disk = lines

            if lines == old:
                print(f"[Parser] {path.name}: no changes.")
                if path.exists():
                    self.unchanged_paths.append(rel)
                continue
            written.append(path)

        written += self.apply_image_items(items, root)
        return written

    # ------------------------------------------------------------------
    # misc
    # ------------------------------------------------------------------
    @classmethod
    def parse_finished(cls, response_text: str) -> str | None:
        """
        Inputs: response_text (str) - raw LLM reply.
        Output: str|None - the summary after "### task finished:", or None if the
        reply is not a finish signal (see control_match).
        """
        m = cls.control_match(cls.FINISHED_RE, response_text)
        return m.group("spec").strip() if m else None

    @classmethod
    def is_wait_signal(cls, response_text: str) -> bool:
        """
        Inputs: response_text (str) - raw LLM reply.
        Output: bool - True when the reply's first window (or, with no window, its
        first line) is the wait signal "### This is waiting for later file part
        signal" (WAIT_SIGNAL_RE); the task checklist window is ignored.
        """
        rest = cls.split_checklist(response_text or "")[0]
        windows = cls.extract_windows(rest)
        first = windows[0] if windows else rest
        return bool(cls.WAIT_SIGNAL_RE.match(cls.LEADING_BLANK_LINES_RE.sub("", first)))

    VALID_NEED_ITEMS = ("folder hierarchy, file hierarchy: <file>, file content: <file>, "
                        "file content: <file>: [kind, name], session task, current task "
                        "list, full traceback")

    def unresolved_reason(self, response_text: str) -> str | None:
        """
        Inputs: response_text (str) - raw LLM reply (file requests already answered).
        Output: str|None - why the reply cannot be resolved, for the short protocol
        reminder (protocol_mixin.reminder_prompt); None when it can be used. Cannot be
        resolved: a ### I need request that names no valid item, the wait signal when
        no part is pending, code windows of which none has a recognized header
        (format_problem), or text with no window, header or control line at all. A
        valid control reply, a reply with a usable window, or a checklist alone (the
        no-changes nudge handles that) is resolvable.
        """
        text = response_text or ""
        extra = self.control_match(self.EXTRA_SCRIPT_RE, text)
        if extra and not self.parse_extra_file_request(text):
            lines = self.extra_request_lines(extra.group(0)) or [""]
            asked = "; ".join(f"'### I need: {line}'" for line in lines)
            return (f"{asked} names nothing I can send (valid items: "
                    f"{self.VALID_NEED_ITEMS}). Everything you asked for earlier is "
                    "already in this chat; if you have what you need, send the code "
                    "windows now.")
        if any(self.control_match(rx, text) for rx in
               (self.EXTRA_SCRIPT_RE, self.EXTERNAL_ACTION_RE, self.TABLE_SQL_RE,
                self.TABLE_QUERY_RE, self.FINISHED_RE)):
            return None
        if self.is_wait_signal(text):
            return (f"it was the wait signal ({WAIT_SIGNAL}), but nothing more is coming: "
                    "my last message was complete, so answer it now.")
        problem = self.format_problem(text)
        if problem:
            m = re.search(r"NOT applied: (.*?) had no header line", problem, re.DOTALL)
            which = m.group(1) if m else "every code window"
            return (f"{which} had no header line the parser recognizes; copy the "
                    "header words exactly from the list below.")
        rest, raw = self.split_checklist(text)
        header_re = getattr(self, "HEADER_RE", self.ANY_HEADER_RE)
        if (raw is None and not self.extract_windows(rest)
                and not self.ANY_HEADER_RE.search(rest) and not header_re.search(rest)):
            if not rest.strip():
                return "it was empty."
            return ("it had no code window: write everything inside ``` windows, "
                    "nothing outside them.")
        return None
