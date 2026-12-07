"""
local/runner.py - one way to run a task, shared by the GUI, the command line and the tests.

    python -m local.runner --llm claude --task "Add a --json flag to cli.py" --root ~/proj
    python -m local.runner --llm chatgpt --task-file task.txt --root ./demo --output ./demo_out
    python -m local.runner --llm claude --project my_proj --sync "src/" --root ./proj   # sync only

Every run goes through the same steps, whoever starts it:
    build_cfg()   form / argparse values -> a validated cfg dict
    run_job(cfg)  copy the root into the output folder (prepare_output), make the bot
                  (make_bot), name its log folder, run bot.run(...) guarded against a closed
                  browser (guarded), always stop the bot (stop_bot)

Logs: one folder per chat title, log/<chat title>/, holding meta.json (what all its
sessions share: the resume token, every chat URL) and history.jsonl (every exchange of
every session); in it ONE folder per run, <YYYYMMDD_HHMMSS>_<task>/ (the bot's session
folder):
    session_meta.json (also the task checklist and its history), file_history/
                  written by the session
    console.log   everything the run printed (RunLog; appended while it runs)
    run.json      what was run and how it ended: source (gui / cli / test), LLM, task,
                  folders, status, result, duration
A run without a title gets "[<bot> autobot]: <output folder name>" (as the agents do).
There is no log/gui_runs/ any more: the GUI's "📜 Show log" lists log/*/*/run.json, so
runs started from the command line or a test show up there too.
"""
import argparse
import asyncio
import importlib
import json
import os
import re
import shutil
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

# This file lives in <project>/local/: put the project root on sys.path so
# `python local/runner.py` works as well as `python -m local.runner`.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from local.ignore_rules import IgnoreRules, parse_ignore_text  # noqa: E402  (needs sys.path)
from local.reply_protocol import ReplyProtocol                 # noqa: E402

LOG_ROOT = PROJECT_ROOT / "log"   # the sessions write log/<time>_<task>/ under the project root
RUN_META_NAME = "run.json"        # per-run record (RunLog) inside the run's log folder
CONSOLE_NAME = "console.log"      # the run's console output inside the run's log folder

# The agents' test folder: never copied from the input root, whatever the Ignore list says.
ALWAYS_IGNORE = (".autotest",)

# Test files: the project's own programs every check runs after the LLM's tests (each
# must exit with code 0). A name matches at any depth, a path with "/" is relative to the
# output folder (local/ignore_rules.py syntax). For a language with none of them, its
# agent runs the program it finds by itself.
DEFAULT_TEST_FILES = ("main.py", "main.js", "index.js", "index.html", "main.cpp",
                      "Main.java", "main.go", "Program.cs", "Main.lean")

# LLM name (GUI / cfg["llm"]) -> class name stored under "bot" in log/<run>/meta.json
LLMS = {"ChatGPT": "ChatGPTSession", "Claude": "ClaudeSession", "Gemini": "GeminiSession",
        "DeepSeek": "DeepSeekSession", "Local": "LocalSession"}
# "Local" = a local LLM over its OpenAI-compatible API, no browser (local_session.py).

# LLMs that only work signed in: every run uses the saved Chrome profile for them.
LOGIN_REQUIRED = frozenset({"Claude", "DeepSeek"})

# Chrome remote-debugging ports of the Gemini and DeepSeek persistent profiles (ChatGPT
# uses 9222 and Claude 9223, so a Chrome left over from one LLM never answers for another).
GEMINI_DEBUG_PORT = 9224
DEEPSEEK_DEBUG_PORT = 9225

# Claude run modes.
NORMAL_MODE, PROJECT_MODE = "Normal", "Project"

BROWSER_POLL_SEC = 1.0    # how often a run checks that its browser window is still there
BOT_STOP_TIMEOUT = 15     # seconds bot.stop() may take (a dead browser can hang it)

# Ignore defaults. COMMON_IGNORES is in every run: version control, editors, OS files, and
# the caches / dependency folders / compiled artefacts of every language. LANGUAGE_IGNORES
# adds, per language found in the input root (agent kind -> entries), output names that can
# also be real source folders elsewhere, so they are only skipped where that language uses
# them. Syntax: local/ignore_rules.py.
COMMON_IGNORES = (
    # version control, editors, OS
    ".git", ".hg", ".svn", ".idea", ".vscode", ".vs", ".DS_Store", "Thumbs.db",
    ".history", "*.swp",
    # Python
    "__pycache__", "*.pyc", ".venv", "venv", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    ".tox", ".nox", "*.egg-info", ".ipynb_checkpoints",
    # JavaScript / web
    "node_modules", ".next", ".nuxt", ".parcel-cache", ".turbo", ".svelte-kit", "coverage",
    ".cache",
    # C / C++
    "cmake-build-*", "CMakeFiles", "*.o", "*.obj",
    # Java / Kotlin
    ".gradle", "*.class",
    # C# / .NET
    ".nuget", "TestResults",
    # Lean
    ".lake", "lake-packages",
    # LaTeX
    "*.aux", "*.synctex.gz", "*.fdb_latexmk", "*.fls", "_minted-*",
)
LANGUAGE_IGNORES = {
    "python": ("build", "dist"),
    "cpp": ("build", "out"),
    "javascript": ("dist", "build"),
    "web": ("dist", "build"),
    "java": ("out", "target", "build", ".mvn", "bin"),
    "csharp": ("bin", "obj", "packages"),
    "go": ("build", "bin", "vendor"),
    "lean": ("build",),
    "latex": ("*.log", "*.out", "*.toc", "*.bbl", "*.blg"),
    "markdown": ("build", "dist", "site", "_site", ".obsidian"),
    "text": ("build", "dist"),
}

# Folders never entered while the input root is scanned for its languages, and how many
# files are looked at at most (so a huge folder never stalls a run's start).
SCAN_SKIP = tuple(dict.fromkeys(
    COMMON_IGNORES + tuple(e for v in LANGUAGE_IGNORES.values() for e in v if "*" not in e)))
SCAN_LIMIT = 3000

# Run status (run.json "status") -> icon shown in front of the result line.
STATUS_ICON = {"success": "✅", "unresolved": "⚠️", "stopped": "⏹️", "failed": "❌",
               "detached": "⏹️"}


# ===========================================================================
# Messages (English / 中文) - the GUI merges these into its own I18N table
# ===========================================================================

DEFAULT_LANG = "en"

TEXT: dict[str, dict[str, str]] = {
    "done_success": {"en": "Finished: success.", "zh": "完成：成功。"},
    "done_unresolved": {"en": "Finished: not resolved (see the log).",
                        "zh": "完成：未解决（见日志）。"},
    "synced": {"en": "Synced to project '{project}': {counts}.",
               "zh": "已同步到项目“{project}”：{counts}。"},
    "nothing_matched": {"en": "nothing matched", "zh": "没有匹配的文件"},
    "count_updated": {"en": "{n} updated", "zh": "{n} 个已更新"},
    "count_unchanged": {"en": "{n} unchanged", "zh": "{n} 个未变"},
    "count_missing": {"en": "{n} missing", "zh": "{n} 个缺失"},
    "count_unsupported": {"en": "{n} unsupported", "zh": "{n} 个不支持"},
    "stopped": {"en": "Stopped.", "zh": "已停止。"},
    "browser_gone": {"en": "Stopped: {reason}.", "zh": "已停止：{reason}。"},
    "failed": {"en": "Failed: {exc}", "zh": "失败：{exc}"},
    # build_cfg
    "err_project_name": {"en": "Enter the Claude project name (project mode).",
                         "zh": "请输入 Claude 项目名称（项目模式）。"},
    "err_nothing": {"en": "Nothing to do: describe the task, or list the files to sync "
                          "(project mode with an empty task only syncs files).",
                    "zh": "无事可做：请填写任务，或列出要同步的文件（项目模式下任务留空则只同步"
                          "文件）。"},
    "err_task": {"en": "Describe the task.", "zh": "请填写任务。"},
    "err_root_required": {"en": "Choose the input root folder (it is required).",
                          "zh": "请选择输入根文件夹（必填）。"},
    "err_root_file": {"en": "The input root folder is a file, not a folder: {path}",
                      "zh": "输入根文件夹是一个文件，不是文件夹：{path}"},
    "err_root_create": {"en": "Could not create the input root folder {path}: {exc}",
                        "zh": "无法创建输入根文件夹 {path}：{exc}"},
    "err_output_inside": {"en": "The output folder must not be inside the input root folder "
                                "(it may be the root itself, to edit in place).",
                          "zh": "输出文件夹不能位于输入根文件夹内（但可以就是根文件夹本身，即原地修改）。"},
    "err_output_file": {"en": "The output folder is a file: {path}",
                        "zh": "输出文件夹是一个文件：{path}"},
    "err_unknown_llm": {"en": "Unknown LLM: {llm} (expected one of {names}).",
                        "zh": "未知的 LLM：{llm}（可选：{names}）。"},
}


def t(lang: str | None, key: str, **kw) -> str:
    """
    Inputs: lang (str | None) - "en" or "zh" (anything else = DEFAULT_LANG); key (str) - a
    TEXT key; kw - values for the text's {placeholders}.
    Output: str - the text in that language (English when it has no translation; the key
    itself for an unknown key).
    """
    texts = TEXT.get(key)
    if texts is None:
        return key
    text = texts.get(lang or DEFAULT_LANG) or texts[DEFAULT_LANG]
    return text.format(**kw) if kw else text


# ===========================================================================
# Agent prompt (one protocol for every language)
# ===========================================================================

# The all-language prompt with the docker/ folder rule (llm/protocols/docker_protocol.py).
COMBINED_SOURCE = ("llm.protocols.docker_protocol", "COMBINED_AGENT_PROMPT")


def load_prompt(module: str, attr: str) -> str:
    """
    Inputs: module (str) - a protocol module; attr (str) - the prompt's name in it.
    Output: str - the prompt text; "" (with a message) when it cannot be imported.
    """
    try:
        return getattr(importlib.import_module(module), attr, "") or ""
    except Exception as exc:
        print(f"[Run] Could not load the prompt {module}.{attr}: {exc}")
        return ""


PROMPT_EN = load_prompt(*COMBINED_SOURCE)
PROMPT_ZH = load_prompt(COMBINED_SOURCE[0], COMBINED_SOURCE[1] + "_ZH")


def default_prompt(lang: str = DEFAULT_LANG) -> str:
    """
    Inputs: lang (str) - interface language.
    Output: str - the combined all-language prompt in that language (English when no
    Chinese one exists). The GUI fills its Agent prompt field with it; the command line
    and the tests use it unless told otherwise, so all three send the same protocol.
    """
    return PROMPT_ZH if lang == "zh" and PROMPT_ZH else PROMPT_EN


# ===========================================================================
# Folders and Ignore defaults
# ===========================================================================

def needs_login(llm: str | None) -> bool:
    """
    Inputs: llm (str | None) - an LLM name from LLMS.
    Output: bool - True when that LLM only works signed in (LOGIN_REQUIRED).
    """
    return llm in LOGIN_REQUIRED


def clean_path(text: str | None) -> str:
    """
    Inputs: text (str | None) - a path typed or pasted into a form field / argument.
    Output: str - stripped of whitespace and the quotes Windows adds to "Copy as path".
    """
    return (str(text) if text is not None else "").strip().strip('"').strip("'").strip()


def folder_dir(text: str | None) -> Path | None:
    """
    Inputs: text (str | None) - a folder field (the input root).
    Output: Path | None - the folder, resolved, when the field names an existing folder;
    None otherwise (empty field, missing folder or a file).
    """
    if not clean_path(text):
        return None
    out = Path(clean_path(text)).expanduser().resolve()
    return out if out.is_dir() else None


def scan_files(folder: Path | None, rules: IgnoreRules | None = None,
               limit: int = SCAN_LIMIT) -> list[str]:
    """
    Inputs: folder (Path | None) - the input root (None = nothing to scan); rules
    (IgnoreRules | None) - which files count (None = everything outside SCAN_SKIP);
    limit (int) - most files looked at.
    Output: list[str] - file names found under the folder (ignored folders are not
    entered, Include applied), used to tell which languages the folder holds.
    """
    if folder is None:
        return []
    rules, names = rules if rules is not None else IgnoreRules(SCAN_SKIP), []
    for rel in rules.iter_files(folder):
        names.append(rel.name)
        if len(names) >= limit:
            break
    return names


def input_kinds(root_s: str | None) -> set[str]:
    """
    Inputs: root_s (str | None) - the input root folder.
    Output: set[str] - every agent kind whose files appear in that folder (empty when
    it does not exist or is not given).
    """
    names = scan_files(folder_dir(root_s))
    return {k for k in map(ReplyProtocol.agent_kind_for_path, names) if k}


def default_ignore_list(kinds) -> list[str]:
    """
    Inputs: kinds (Iterable[str]) - agent kinds found in the input root.
    Output: list[str] - COMMON_IGNORES followed by every kind's LANGUAGE_IGNORES (no
    duplicates, kinds in a fixed order).
    """
    kinds, entries = set(kinds), list(COMMON_IGNORES)
    for kind in LANGUAGE_IGNORES:
        if kind in kinds:
            entries += LANGUAGE_IGNORES[kind]
    return list(dict.fromkeys(entries))


def default_ignore(kinds=()) -> list[str]:
    """
    Inputs: kinds (Iterable[str]) - agent kinds found in the input root.
    Output: list[str] - the default Ignore list for them (default_ignore_list). The GUI's
    Ignore chips start with it; the command line and the tests use it when no list is given.
    """
    return default_ignore_list(kinds)


def default_test_files() -> list[str]:
    """
    Inputs: none.
    Output: list[str] - DEFAULT_TEST_FILES as a list: the GUI's Test files chips start
    with it; the command line uses it when no --test-file is given.
    """
    return list(DEFAULT_TEST_FILES)


def chip_values(value) -> list[str]:
    """
    Inputs: value (list[str] | str | None) - an Include / Ignore list (chips, repeated
    arguments) or comma-separated text.
    Output: list[str] - the patterns, one per entry ("a, b" gives two), stripped, without
    empty ones or duplicates.
    """
    return parse_ignore_text(value)


def seed_output(src: Path, dst: Path, ignore: list[str] | None = None) -> None:
    """
    Inputs: src (Path) - the input root; dst (Path) - the output folder (not src and not
    inside it); ignore (list[str] | None) - the Ignore list; None = SCAN_SKIP.
    Output: None. Creates dst and copies every file of src that dst lacks, skipping the
    ignored files and folders (ignored folders are not even entered) and ALWAYS_IGNORE.
    Never overwrites, so earlier output edits survive a re-run. Include is not applied:
    every file is copied so the project still builds.
    """
    rules = IgnoreRules([*(SCAN_SKIP if ignore is None else ignore), *ALWAYS_IGNORE])
    dst.mkdir(parents=True, exist_ok=True)
    for rel in rules.iter_files(src, include=False):
        f, out = src / rel, dst / rel
        if not f.is_file() or out.exists():
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, out)


def is_project_mode(llm: str, mode: str) -> bool:
    """
    Inputs: llm (str) - selected LLM; mode (str) - NORMAL_MODE or PROJECT_MODE.
    Output: bool - True only for Claude in project mode (other LLMs have no projects).
    """
    return llm == "Claude" and mode == PROJECT_MODE


def parse_sync_patterns(text) -> list[str]:
    """
    Inputs: text (str | list[str] | None) - "Files to sync": patterns separated by new
    lines or commas (a line starting with "re:" or "!re:" is one regex and is never
    split), or a list of such lines (repeated --sync arguments).
    Output: list[str] - the stripped, non-empty patterns in order.
    """
    lines = text if isinstance(text, (list, tuple)) else (text or "").splitlines()
    patterns = []
    for line in lines:
        line = str(line).strip()
        if not line:
            continue
        parts = [line] if line.startswith(("re:", "!re:")) else line.split(",")
        patterns += [clean_path(p) for p in parts if clean_path(p)]
    return patterns


def sync_ignores(ignore: list[str] | None, default_names) -> tuple[list[str] | None, list[str]]:
    """
    Inputs: ignore (list[str] | None) - the run's Ignore list (cfg["ignore"]; None = not
    given); default_names (Iterable[str]) - the session's SYNC_SKIP_NAMES.
    Output: (exclude, skip_paths) for a project sync: exclude = default_names plus the
    Ignore list's names/globs (None when ignore is None: keep the session default);
    skip_paths = the Ignore list's paths, root-anchored ("/data/raw").
    """
    if ignore is None:
        return None, []
    rules = IgnoreRules(ignore)
    return sorted(set(default_names) | set(rules.names)), [f"/{p}" for p in rules.paths]


# ===========================================================================
# Log folder naming: log/<YYYYMMDD_HHMMSS>_<task>/
# ===========================================================================

LOG_NAME_TASK_CHARS = 10   # task characters kept in a run's log folder name


def log_folder_name(start_time: str, task: str | None) -> str:
    """
    Inputs: start_time (str) - "YYYYMMDD_HHMMSS"; task (str | None) - the run's task
    (or its label, e.g. "sync my_proj").
    Output: str - "<start_time>_<task>", the same rule as ChatSession.log_folder_name:
    every run of characters that are not letters, digits, "_" or "-" becomes one "_"; a
    task longer than LOG_NAME_TASK_CHARS keeps its first LOG_NAME_TASK_CHARS characters
    plus "_and_more". No task: start_time alone.
    """
    slug = re.sub(r"[^\w\-]+", "_", (task or "").strip()).strip("_")
    if len(slug) > LOG_NAME_TASK_CHARS:
        slug = slug[:LOG_NAME_TASK_CHARS].rstrip("_") + "_and_more"
    return f"{start_time}_{slug}" if slug else start_time


def unique_folder(path: Path) -> Path:
    """
    Inputs: path (Path) - a wanted folder.
    Output: Path - path itself when it does not exist yet, else path + "_2", "_3", ...
    """
    new, n = path, 2
    while new.exists():
        new, n = path.with_name(f"{path.name}_{n}"), n + 1
    return new


def run_label(cfg: dict) -> str:
    """
    Inputs: cfg (dict) - a run's cfg.
    Output: str - what names its log folder: the task, or "sync <project>" for a
    sync-only run.
    """
    task = (cfg.get("task") or "").strip()
    if not task and cfg.get("sync_only"):
        return f"sync {cfg.get('project') or ''}".strip()
    return task


def name_session(bot, label: str) -> Path:
    """
    Inputs: bot - a ChatSession not started yet; label (str) - run_label(cfg).
    Output: Path - the bot's log folder, now log/<chat title>/<time>_<label>/. Uses the
    session's own _name_session_dir when it has one (it then does not rename again in
    run()); otherwise points session_dir, log_dir and the file history at the new name
    itself. Never raises.
    """
    namer = getattr(bot, "_name_session_dir", None)
    if callable(namer):
        try:
            namer(label)
        except Exception as exc:
            print(f"[Run] Could not name the log folder: {exc}")
        return Path(bot.session_dir)
    try:
        root = Path(getattr(bot, "log_root", "log"))
        old = Path(bot.session_dir)
        new = unique_folder(root / log_folder_name(bot.chat_start_time, label))
        if old.exists():
            old.rename(new)
        bot.session_dir, bot.log_dir = new, str(new)
        history = getattr(bot, "file_history", None)
        if history is not None:
            history.dir = new / "file_history"
            history.index_path = history.dir / "index.json"
    except Exception as exc:
        print(f"[Run] Could not name the log folder: {exc}")
    return Path(bot.session_dir)


# ===========================================================================
# RunLog: console.log + run.json in the run's log folder
# ===========================================================================

class RunLog:
    """
    One run's console output and record, saved in the run's own log folder
    log/<time>_<task>/ (the bot's session folder): console.log (the text, appended while
    the run goes, so it survives a crash) and run.json (what was run and how it ended).
    Text printed before the bot exists (copying the root, ...) is kept in memory and
    written once the folder is known (attach). A run that fails before it has a bot gets
    a folder of its own on finish. Write errors are printed once and then ignored: a log
    that cannot be written never stops a run. Thread-safe (the GUI appends from its page
    thread while the run attaches from its worker thread).
    """

    def __init__(self, cfg: dict, source: str = "gui"):
        """
        Inputs: cfg (dict) - the run's validated cfg (build_cfg); source (str) - who
        started it: "gui", "cli" or "test".
        Output: None. Nothing is written yet (see attach).
        """
        self.started = time.time()
        self.stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.label = run_label(cfg)
        self.folder: Path | None = None
        self.id: str | None = None
        self.ok = True
        self._buffer: list[str] = []
        self._lock = threading.RLock()
        first = (cfg.get("task") or "").strip().splitlines()
        self.meta = {
            "id": None,
            "source": source,
            "started": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "started_ts": self.started,
            "finished": None,
            "seconds": None,
            "llm": cfg.get("llm", ""),
            "task": cfg.get("task", ""),
            "root": str(cfg.get("root", "")),
            "output": str(cfg.get("output", "")),
            "project": cfg.get("project"),
            "sync_only": bool(cfg.get("sync_only")),
            "docker": bool(cfg.get("docker")),
            "status": "running",
            "result": "",
            "pid": os.getpid(),
        }
        self._buffer.append(f"[Run] {self.meta['started']} · {source} · {self.meta['llm']} · "
                            f"{first[0] if first else self.meta['project'] or ''}\n")

    @property
    def log_path(self) -> Path | None:
        """Inputs: none. Output: Path | None - <folder>/console.log (None until attached)."""
        return self.folder / CONSOLE_NAME if self.folder else None

    @property
    def meta_path(self) -> Path | None:
        """Inputs: none. Output: Path | None - <folder>/run.json (None until attached)."""
        return self.folder / RUN_META_NAME if self.folder else None

    def _fail(self, exc: Exception) -> None:
        """
        Inputs: exc (Exception) - why the log could not be written.
        Output: None. Prints it to the real console (not into the run's own log) and
        stops writing this log.
        """
        first, self.ok = self.ok, False   # set first: a failing print must not loop
        if first:
            try:
                print(f"[Run] Could not write the run log in {self.folder}: {exc}",
                      file=sys.__stderr__)
            except Exception:             # the console itself can be on the full disk
                pass

    def _write_meta(self) -> None:
        """
        Inputs: none.
        Output: None. Rewrites run.json atomically (temp file + rename). Raises OSError.
        """
        tmp = self.meta_path.with_name(RUN_META_NAME + ".tmp")
        tmp.write_text(json.dumps(self.meta, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.meta_path)

    def attach(self, folder: str | Path) -> None:
        """
        Inputs: folder (str|Path) - the run's log folder (bot.session_dir, already named).
        Output: None. From now on the log is written there: the buffered text goes into
        console.log and run.json is created with status "running". A second call does
        nothing.
        """
        with self._lock:
            if self.folder is not None:
                return
            self.folder = Path(folder).resolve()
            self.id = self.meta["id"] = self.folder.name
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                with self.log_path.open("a", encoding="utf-8", errors="replace") as f:
                    f.write("".join(self._buffer))
                self._write_meta()
            except OSError as exc:
                self._fail(exc)
            self._buffer = []

    def _attach_default(self) -> None:
        """
        Inputs: none.
        Output: None. For a run that ended before it had a bot (bad folder, a crash in
        make_bot ...): attaches to a new folder log/<start time>_<task>/ of its own.
        """
        self.attach(unique_folder(LOG_ROOT / log_folder_name(self.stamp, self.label)))

    def append(self, text: str) -> None:
        """
        Inputs: text (str) - console output the run just printed.
        Output: None. Appends it to console.log (kept in memory until attach).
        """
        if not text:
            return
        with self._lock:
            if self.folder is None:
                self._buffer.append(text)
                return
            if not self.ok:
                return
            try:
                with self.log_path.open("a", encoding="utf-8", errors="replace") as f:
                    f.write(text)
            except OSError as exc:
                self._fail(exc)

    def finish(self, status: str, result: str) -> None:
        """
        Inputs: status (str) - "success", "unresolved", "stopped", "failed" or
        "detached"; result (str) - the status line shown, e.g. "✅ Finished: success.".
        Output: None. Appends the result to console.log and records it, the end time and
        the duration in run.json (attaching to a folder of its own first when the run
        never got one).
        """
        with self._lock:
            if self.folder is None:
                self._attach_default()
            self.append(f"\n[Run] {result}\n")
            if not self.ok:
                return
            self.meta.update(status=status, result=result,
                             finished=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                             seconds=round(time.time() - self.started, 1))
            try:
                self._write_meta()
            except OSError as exc:
                self._fail(exc)


def load_run_logs() -> list[dict]:
    """
    Inputs: none.
    Output: list[dict] - every run record log/<chat title>/<run>/run.json (and
    log/<run>/run.json of a run that ended before it had a session), newest first: its
    fields plus "id" (the folder name), "dir", "meta_path" and "log_path" (str).
    Unreadable files are skipped.
    """
    logs = []
    if not LOG_ROOT.is_dir():
        return logs
    paths = [*LOG_ROOT.glob(f"*/*/{RUN_META_NAME}"), *LOG_ROOT.glob(f"*/{RUN_META_NAME}")]
    for meta_path in paths:
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(meta, dict):
            continue
        folder = meta_path.parent
        logs.append({**meta, "id": folder.name, "dir": str(folder),
                     "meta_path": str(meta_path), "log_path": str(folder / CONSOLE_NAME)})
    logs.sort(key=lambda e: (float(e.get("started_ts") or 0), e["id"]), reverse=True)
    return logs


def process_alive(pid) -> bool:
    """
    Inputs: pid (int | None) - a process id saved in run.json.
    Output: bool - True when that process still runs (POSIX only; always False on
    Windows, where os.kill(pid, 0) would end the process).
    """
    if os.name == "nt":
        return False
    try:
        os.kill(int(pid), 0)
    except (TypeError, ValueError, ProcessLookupError):
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def run_log_state(entry: dict, current_id: str | None = None) -> str:
    """
    Inputs: entry (dict) - a load_run_logs() entry; current_id (str | None) - the id of
    the run this process is running now (the GUI's), if any.
    Output: str - its status. A record still "running" is "running" when it is this
    process's current run, or another process (a command-line run, a test) that is still
    alive; otherwise "interrupted" (closed or crashed mid-run).
    """
    status = str(entry.get("status") or "?")
    if status != "running":
        return status
    pid = entry.get("pid")
    if pid == os.getpid():
        return "running" if current_id == entry.get("id") else "interrupted"
    return "running" if process_alive(pid) else "interrupted"


def delete_run_log(entry: dict) -> bool:
    """
    Inputs: entry (dict) - a load_run_logs() entry (not a running one).
    Output: bool - True when its run.json and console.log are gone. The rest of the run's
    folder (session_meta.json, file history: the AI records) is kept; the folder itself
    is removed only when nothing else is left in it. Only run folders of LOG_ROOT
    (log/<chat title>/<run>/ or log/<run>/) are touched.
    """
    folder = Path(entry["dir"]).resolve()
    root = LOG_ROOT.resolve()
    if root not in (folder.parent, folder.parent.parent):
        return False
    ok = True
    for name in (RUN_META_NAME, CONSOLE_NAME):
        try:
            (folder / name).unlink(missing_ok=True)
        except OSError:
            ok = False
    try:
        folder.rmdir()                       # only when empty
    except OSError:
        pass
    return ok


# ===========================================================================
# Running a pipeline
# ===========================================================================

# Playwright's call log repeats an action's arguments: fill("<the whole prompt>").
_LONG_ARG = re.compile(
    r'(\b(?:fill|type|insert_text|press_sequentially)\(")(.*?)("\))(?=[ \t]*(?:\n\s*- |\n?\Z))',
    re.S)


def short_error(exc: BaseException, keep: int = 80) -> str:
    """
    Inputs: exc (BaseException) - the caught error; keep (int) - characters kept of each
    long text argument in Playwright's call log.
    Output: str - str(exc) with every fill("...") / type("...") argument cut to `keep`
    characters plus its length, so prompts and file contents are not printed.
    """
    def cut(m: re.Match) -> str:
        """
        Inputs: m (re.Match) - one fill("...") call found in the call log.
        Output: str - the same call with its text argument shortened.
        """
        arg = m.group(2)
        if len(arg) <= keep:
            return m.group(0)
        head = " ".join(arg[:keep].split())
        return f'{m.group(1)}{head}… [{len(arg)} chars]{m.group(3)}'
    return _LONG_ARG.sub(cut, str(exc))


def print_short_traceback(exc: BaseException) -> None:
    """
    Inputs: exc (BaseException) - the error that ended a run.
    Output: None. Prints its traceback to stderr with a shortened message (short_error):
    Playwright's call log would otherwise repeat the whole prompt twice.
    """
    kind = type(exc).__qualname__
    if type(exc).__module__ != "builtins":
        kind = f"{type(exc).__module__}.{kind}"
    print("Traceback (most recent call last):\n"
          + "".join(traceback.format_tb(exc.__traceback__))
          + f"{kind}: {short_error(exc)}", file=sys.stderr)


def make_bot(cfg: dict):
    """
    Inputs: cfg (dict) - run values: "llm" ("ChatGPT", "Claude", "Gemini" or "DeepSeek"),
    "prompt", "login" (bool; always on for a LOGIN_REQUIRED LLM), "headless", "retries",
    "title"; optional "project" (str|None) and "sync" (list[str]) for Claude project
    mode, "ignore" (list[str]|None) - also applied to the project sync, "docker" (bool).
    Output: ChatGPTSession | ClaudeSession | GeminiSession | DeepSeekSession configured
    from cfg. Imported lazily, so importing this module does not need playwright. Raises
    ValueError for an unknown LLM name. The chat title is built from the project name
    (project mode) or the title.
    """
    skill = cfg.get("prompt") or None
    llm = cfg["llm"]
    login = bool(cfg.get("login")) or needs_login(llm)
    headless = bool(cfg.get("headless"))
    if llm == "ChatGPT":
        from llm.session.chatgpt_session import ChatGPTSession
        bot = ChatGPTSession(headless=headless, login_to_chatgpt=login, agent_skill=skill)
    elif llm == "Claude":
        from llm.session.claude_session import ClaudeSession
        exclude, skip_paths = sync_ignores(cfg.get("ignore"), ClaudeSession.SYNC_SKIP_NAMES)
        sync = list(cfg.get("sync") or [])
        if sync:                        # ignored paths are removed from what the patterns pick
            sync += [f"!{p}" for p in skip_paths]
        bot = ClaudeSession(headless=headless, login_to_claude=login,
                            agent_skill=skill, project_name=cfg.get("project"),
                            project_sync=sync, project_sync_exclude=exclude)
    elif llm == "Gemini":
        from llm.session.gemini_session import GeminiSession
        bot = GeminiSession(headless=headless, login_to_gemini=login,
                            agent_skill=skill, debug_port=GEMINI_DEBUG_PORT)
    elif llm == "DeepSeek":
        from llm.session.deepseek_session import DeepSeekSession
        bot = DeepSeekSession(headless=headless, login_to_deepseek=login,
                              agent_skill=skill, debug_port=DEEPSEEK_DEBUG_PORT)
    elif llm == "Local":
        from llm.session.local_session import LocalSession
        bot = LocalSession(base_url=cfg.get("local_url") or None,
                           model=cfg.get("local_model") or None, agent_skill=skill)
    else:
        raise ValueError(f"Unknown LLM: {llm!r} (expected one of {list(LLMS)})")
    bot.max_retries = int(cfg.get("retries", 6))
    bot.run_in_docker = bool(cfg.get("docker"))
    name = cfg.get("project") or cfg.get("title")
    if name:
        bot.chat_title = f"[{bot.__class__.__name__} autobot]: {name}"
    return bot


def prepare_output(cfg: dict) -> Path:
    """
    Inputs: cfg (dict) - cfg["root"], cfg["output"], cfg["ignore"].
    Output: Path - the folder the run works in (cfg["output"]). When it is the root,
    nothing is copied (edited in place); otherwise the root's files minus the Ignore list
    are copied in first with seed_output (nothing overwritten).
    """
    root, dst = cfg["root"], cfg["output"]
    if dst != root:
        seed_output(root, dst, cfg.get("ignore"))
    return dst


class BrowserGone(Exception):
    """A run stopped because its browser window was closed, crashed or lost its connection."""


def browser_problem(bot) -> str | None:
    """
    Inputs: bot - a ChatSession (or None).
    Output: str | None - why the bot's browser can no longer be used, or None while it is
    fine, not started yet, or stopped on purpose (bot.stop()).
    """
    if bot is None or not getattr(bot, "running", True):
        return None
    try:
        browser = getattr(bot, "browser", None)
        if browser is not None and not browser.is_connected():
            return "the browser window was closed or crashed"
        page = getattr(bot, "page", None)
        if page is not None and page.is_closed():
            return "the chat tab was closed"
    except Exception as exc:                 # the driver itself is gone
        return f"the browser no longer answers ({exc.__class__.__name__})"
    return None


async def watch_browser(bot, work: asyncio.Task, state: dict) -> None:
    """
    Inputs: bot - the run's session; work (asyncio.Task) - the run, cancelled when the
    browser goes away; state (dict) - receives "reason" (str) when it does.
    Output: None. Every BROWSER_POLL_SEC, until work is done: hooks a "crash" listener on
    the bot's current page and checks browser_problem(bot). On a problem it prints it,
    stores it and cancels work, so a closed or crashed window ends the run at once.
    """
    hooked = None
    while not work.done():
        page = getattr(bot, "page", None)
        if page is not None and page is not hooked:
            try:
                page.on("crash", lambda *_, p=page: state.__setitem__("crashed", p))
            except Exception:
                pass
            hooked = page
        reason = ("the chat tab crashed" if page is not None and state.get("crashed") is page
                  else browser_problem(bot))
        if reason:
            state["reason"] = reason
            print(f"\n[Run] Stopping the run: {reason}.")
            work.cancel()
            return
        await asyncio.sleep(BROWSER_POLL_SEC)


async def guarded(bot, coro):
    """
    Inputs: bot - the session coro drives; coro - the run's work (bot.run(...), a sync).
    Output: what coro returns. Runs coro with watch_browser beside it. Raises BrowserGone
    (with the reason) when the browser window was closed or crashed. Stop (cancelling
    the caller) still raises CancelledError, and other errors pass through unchanged.
    """
    state: dict = {}
    work = asyncio.ensure_future(coro)
    watch = asyncio.create_task(watch_browser(bot, work, state))
    try:
        return await work
    except asyncio.CancelledError:
        if state.get("reason"):              # cancelled by watch_browser, not by Stop
            raise BrowserGone(state["reason"]) from None
        raise
    except Exception as exc:
        reason = state.get("reason") or browser_problem(bot)
        if reason:
            raise BrowserGone(reason) from exc
        raise
    finally:
        watch.cancel()


def note_browser_gone(bot, reason: str) -> None:
    """
    Inputs: bot - the run's session; reason (str) - why its browser went away.
    Output: None. Corrects log/<run>/meta.json, where the cancelled pipeline recorded
    "cancelled (stopped by the user)": status "fail", error "stopped: <reason>". Never
    raises.
    """
    try:
        bot.run_status = {**bot.run_status, "status": "fail", "error": f"stopped: {reason}"}
        bot._write_session_meta()
    except Exception as exc:
        print(f"[Run] Could not record why the run stopped: {exc}")


async def stop_bot(bot) -> None:
    """
    Inputs: bot - a session.
    Output: None. Calls bot.stop(), but gives up after BOT_STOP_TIMEOUT seconds (closing a
    browser that died can hang); errors are printed, never raised.
    """
    try:
        await asyncio.wait_for(bot.stop(), BOT_STOP_TIMEOUT)
    except asyncio.TimeoutError:
        print(f"[Run] The browser did not close within {BOT_STOP_TIMEOUT}s; leaving it.")
    except Exception as exc:
        print(f"[Run] Error while stopping the bot: {exc}")


def _start_logging(bot, cfg: dict, run_log: RunLog | None, on_bot) -> None:
    """
    Inputs: bot - the run's new session; cfg (dict); run_log (RunLog | None); on_bot
    (callable(bot) | None) - told about the bot (the GUI keeps it for a forced stop).
    Output: None. Names the bot's log folder log/<chat title>/<time>_<task>/
    (name_session; a task run without a title first gets the agents' default title,
    bot.default_chat_title), points the run log at it (console.log + run.json go there)
    and calls on_bot(bot).
    """
    default_title = getattr(bot, "default_chat_title", None)
    if not getattr(bot, "chat_title", None) and not cfg.get("sync_only") and callable(default_title):
        bot.chat_title = default_title(cfg.get("output"))
    folder = name_session(bot, run_label(cfg))
    if run_log is not None:
        run_log.attach(folder)
    print(f"[Run] Log folder: {folder}")
    if on_bot is not None:
        on_bot(bot)


async def run_job(cfg: dict, run_log: RunLog | None = None, on_bot=None) -> tuple[bool, str]:
    """
    Inputs: cfg (dict) - a validated cfg (build_cfg); run_log (RunLog | None) - where the
    console output is saved (None = not saved here); on_bot (callable | None) - called
    with the bot once it exists and with None after it is stopped.
    Output: (ok, message) - ok (bool) whether the run succeeded, message (str) a one-line
    result. prepare_output() first, then the unified pipeline in the output folder:
    bot.run (no agent is chosen: every file is handled by the agent of its type),
    cfg["test_files"] (programs run on every check; an old cfg["target"] adds one), the
    Ignore list (exclude=...), the
    Include list (include=...) and cfg["run_kwargs"] (extra bot.run arguments, e.g. a
    test's timeout). Always stops the bot (also when cancelled). In Claude project mode the
    files to sync are taken relative to the output folder. A browser window that is
    closed or crashes ends the run with BrowserGone (recorded in meta.json). The GUI,
    the command line and the tests all run tasks through this function.
    """
    if cfg.get("sync_only"):
        return await sync_job(cfg, run_log, on_bot)
    lang = cfg.get("lang", DEFAULT_LANG)
    dst = prepare_output(cfg)
    bot = make_bot(cfg)
    try:
        _start_logging(bot, cfg, run_log, on_bot)
        if cfg.get("project"):
            bot.project_sync_root = dst
        kwargs = dict(task=cfg["task"], target_filename=cfg.get("target"), folder_name=dst,
                      exclude=cfg.get("ignore"), test_files=cfg.get("test_files"),
                      include=cfg.get("include") or None, max_rounds=cfg.get("rounds", 3),
                      del_chat_after_finish=bool(cfg.get("delete_chat")))
        kwargs.update(cfg.get("run_kwargs") or {})
        ok = await guarded(bot, bot.run(**kwargs))
        return bool(ok), t(lang, "done_success" if ok else "done_unresolved")
    except BrowserGone as exc:
        note_browser_gone(bot, str(exc))
        raise
    finally:
        await stop_bot(bot)
        if on_bot is not None:
            on_bot(None)


async def sync_job(cfg: dict, run_log: RunLog | None = None, on_bot=None) -> tuple[bool, str]:
    """
    Inputs: cfg (dict) - a Claude project-mode cfg with an empty task (cfg["sync_only"]);
    run_log, on_bot - as in run_job.
    Output: (ok, message) - ok (bool) is False when sync_project_files recorded a failure;
    message (str) is one line, e.g. "Synced to project 'x': 3 updated, 12 unchanged.".
    prepare_output() first, logs in, finds the project by name (creates it when none
    exists), then uploads the files to sync (new or changed ones only, relative to the
    output folder) through sync_project_files. No chat is started. Always stops the bot.
    Guarded like run_job.
    """
    dst = prepare_output(cfg)
    bot = make_bot(cfg)
    bot.chat_title = None                    # the history titles it "Project sync: ..."
    exclude, skip_paths = sync_ignores(cfg.get("ignore"), bot.SYNC_SKIP_NAMES)
    patterns, bot.project_sync = list(cfg["sync"]), []

    async def work():
        """Inputs: none. Output: dict - sync_project_files' result, after logging in."""
        await bot._initialize_provider()
        return await bot.sync_project_files(
            patterns, root=dst, project_url=bot.project_url, exclude=exclude,
            skip_paths=[*bot.SYNC_SKIP_PATHS, *skip_paths])

    try:
        _start_logging(bot, cfg, run_log, on_bot)
        result = await guarded(bot, work())
    except BrowserGone as exc:
        note_browser_gone(bot, str(exc))
        raise
    finally:
        await stop_bot(bot)
        if on_bot is not None:
            on_bot(None)

    lang = cfg.get("lang", DEFAULT_LANG)
    counts = ", ".join(t(lang, f"count_{k}", n=len(result[k]))
                       for k in ("updated", "unchanged", "missing", "unsupported") if result.get(k))
    ok = bot.run_status.get("status") == "success"
    msg = t(lang, "synced", project=cfg["project"], counts=counts or t(lang, "nothing_matched"))
    if not ok:
        msg += " " + bot.error_summary(bot.run_status.get("error", ""))
    return ok, msg


def build_cfg(llm, task, root_s, output_s, title, prompt, login, headless, delete_chat,
              rounds, retries, mode=NORMAL_MODE, sync_s="", lang=DEFAULT_LANG,
              ignore_s=None, include_s=None, docker=False, test_files_s=None):
    """
    Inputs: the run values (the GUI's form fields, or the command-line arguments): llm
    (str) - a LLMS name; task (str); root_s (str) - the input root folder (the project;
    Include / Ignore are matched inside it); output_s (str) - the output folder (empty =
    the root); title (str) - chat title, or the project name in project mode; prompt
    (str) - the agent prompt; login, headless, delete_chat (bool); rounds, retries (int);
    mode (str) - NORMAL_MODE or PROJECT_MODE (Claude only); sync_s (str | list[str]) - the
    files to sync; lang (str) - language of the messages (stored as cfg["lang"]); ignore_s
    (list[str] | str | None) - the Ignore list (None = the agents' own defaults);
    include_s (list[str] | str | None) - the Include list (empty / None = everything);
    docker (bool); test_files_s (list[str] | str | None) - the Test files (None =
    DEFAULT_TEST_FILES; empty = none listed).
    Output: (cfg, error) - cfg is a dict for run_job() and error is None, or cfg is None
    and error explains what is wrong. The root is required; a root that does not exist
    yet is created, empty, once every other check passed; the output folder may be the
    root (in place) or lie outside it, never inside it. No agent is picked here: during
    the run every file is handled by the agent of its type. A task is
    required, except in Claude project mode: there the title is the project name and is
    required (cfg["project"]), and an empty task means sync only (cfg["sync_only"]).
    """
    if llm not in LLMS:
        return None, t(lang, "err_unknown_llm", llm=llm, names=", ".join(LLMS))
    task, prompt = (task or "").strip(), (prompt or "").strip()

    project = None
    if is_project_mode(llm, mode):
        project = " ".join((title or "").split())
        if not project:
            return None, t(lang, "err_project_name")
    sync_only = bool(project) and not task
    if sync_only and not parse_sync_patterns(sync_s):
        return None, t(lang, "err_nothing")
    if not task and not sync_only:
        return None, t(lang, "err_task")

    root_s = clean_path(root_s)
    if not root_s:
        return None, t(lang, "err_root_required")
    root = Path(root_s).expanduser().resolve()
    if root.exists() and not root.is_dir():
        return None, t(lang, "err_root_file", path=root)
    output_s = clean_path(output_s)
    dst = Path(output_s).expanduser().resolve() if output_s else root
    if dst.exists() and not dst.is_dir():
        return None, t(lang, "err_output_file", path=dst)
    if dst != root and root in dst.parents:
        return None, t(lang, "err_output_inside")
    if not root.exists():
        try:
            root.mkdir(parents=True)
        except OSError as exc:
            return None, t(lang, "err_root_create", path=root, exc=exc)
        print(f"[Run] Created the input root folder (empty): {root}")

    ignore = None if ignore_s is None else chip_values(ignore_s)
    include = chip_values(include_s)
    test_files = default_test_files() if test_files_s is None else chip_values(test_files_s)

    return {
        "llm": llm, "task": task, "root": root, "output": dst,
        "prompt": prompt,
        "title": (title or "").strip(),
        "login": bool(login) or needs_login(llm), "headless": bool(headless),
        "delete_chat": bool(delete_chat),
        "rounds": int(rounds or 1), "retries": int(retries or 0),
        "project": project,
        "sync": parse_sync_patterns(sync_s) if project else [],
        "sync_only": sync_only,
        "ignore": ignore,
        "include": include,
        "test_files": test_files,
        "docker": bool(docker),
        "lang": lang,
        "run_kwargs": {},
    }, None


# ===========================================================================
# Running with a run log from a terminal (command line, tests)
# ===========================================================================

class Tee:
    """File-like object: everything written goes to the real stream and to a RunLog."""

    def __init__(self, run_log: RunLog, original):
        """
        Inputs: run_log (RunLog) - receives the text; original - stream to pass it on to.
        Output: None.
        """
        self.run_log = run_log
        self.original = original

    def write(self, text: str) -> int:
        """
        Inputs: text (str).
        Output: int - number of characters accepted.
        """
        if text:
            self.run_log.append(text)
            try:
                self.original.write(text)
            except Exception:
                pass
        return len(text)

    def flush(self) -> None:
        """Inputs: none. Output: None. Flushes the real stream."""
        try:
            self.original.flush()
        except Exception:
            pass

    def isatty(self) -> bool:
        """Inputs: none. Output: bool - whether the real stream is a terminal."""
        try:
            return bool(self.original.isatty())
        except Exception:
            return False


async def run_logged(cfg: dict, source: str = "cli",
                     raise_errors: bool = False) -> tuple[str, str]:
    """
    Inputs: cfg (dict) - a validated cfg; source (str) - "cli" or "test" (stored in
    run.json); raise_errors (bool) - re-raise an error that ended the run (after it was
    logged) instead of returning "failed".
    Output: (status, result) - status "success", "unresolved", "stopped" or "failed";
    result the status line, e.g. "✅ Finished: success.". Runs run_job(cfg) with stdout /
    stderr copied into a RunLog (console.log + run.json in the run's log folder), like
    the GUI's runs. A cancel (Ctrl+C) is logged as "stopped" and re-raised.
    """
    lang = cfg.get("lang", DEFAULT_LANG)
    run_log = RunLog(cfg, source=source)
    old_out, old_err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = Tee(run_log, old_out), Tee(run_log, old_err)
    status, msg = "failed", t(lang, "failed", exc="?")
    try:
        ok, msg = await run_job(cfg, run_log=run_log)
        status = "success" if ok else "unresolved"
    except asyncio.CancelledError:
        status, msg = "stopped", t(lang, "stopped")
        raise
    except BrowserGone as exc:
        status, msg = "stopped", t(lang, "browser_gone", reason=exc)
        if raise_errors:
            raise
    except Exception as exc:
        print_short_traceback(exc)
        status, msg = "failed", t(lang, "failed", exc=short_error(exc))
        if raise_errors:
            raise
    finally:
        sys.stdout, sys.stderr = old_out, old_err
        result = f"{STATUS_ICON.get(status, '❌')} {msg}"
        run_log.finish(status, result)
        if run_log.folder is not None:
            print(f"[Run] {result}\n[Run] Log: {run_log.folder}")
    return status, f"{STATUS_ICON.get(status, '❌')} {msg}"


# ===========================================================================
# Command line: python -m local.runner ...
# ===========================================================================

# --llm value -> LLMS name
LLM_ARGS = {name.lower(): name for name in LLMS}

# run_logged status -> process exit code
EXIT_CODES = {"success": 0, "unresolved": 1, "failed": 1, "stopped": 130}


def parse_args(argv=None) -> argparse.Namespace:
    """
    Inputs: argv (list[str] | None) - command-line arguments (None = sys.argv[1:]).
    Output: argparse.Namespace - the parsed options (see --help).
    """
    ap = argparse.ArgumentParser(
        prog="python -m local.runner",
        description="Run one agent task, exactly as the GUI's Run button does. The log goes "
                    "to log/<time>_<task>/ (console.log, run.json, meta.json, ...) and "
                    "shows up in the GUI's 📜 Show log.")
    ap.add_argument("--llm", type=str.lower, choices=list(LLM_ARGS), default="chatgpt")
    ap.add_argument("--local-url", default="",
                    help="--llm local: API root of the local server (default: "
                         "LOCAL_LLM_URL, else http://localhost:11434/v1)")
    ap.add_argument("--local-model", default="",
                    help="--llm local: model name (default: LOCAL_LLM_MODEL, else the "
                         "server's first model)")
    task = ap.add_mutually_exclusive_group()
    task.add_argument("--task", help="the task text")
    task.add_argument("--task-file", help="text file holding the task")
    ap.add_argument("--root", required=True,
                    help="input root folder (the project; created empty if missing)")
    ap.add_argument("--output", default="",
                    help="output folder (default: the root, edited in place)")
    ap.add_argument("--title", default="", help="chat title (default: none)")
    ap.add_argument("--project", default="",
                    help="Claude only: run in this claude.ai project (project mode); "
                         "with no task, only sync the --sync files")
    ap.add_argument("--sync", action="append", default=[], metavar="PATTERN",
                    help="project mode: files to sync, relative to the output folder "
                         "(repeatable; 'src/', '*.py', '!tests/', 're:<regex>')")
    ap.add_argument("--include", action="append", default=[], metavar="PATTERN",
                    help="only these files are shown to the LLM (repeatable; default: all)")
    ap.add_argument("--ignore", action="append", default=None, metavar="PATTERN",
                    help="Ignore list, replaces the defaults for the root's languages "
                         "(repeatable)")
    ap.add_argument("--ignore-add", action="append", default=[], metavar="PATTERN",
                    help="added to the Ignore list (defaults or --ignore) (repeatable)")
    ap.add_argument("--no-ignore", action="store_true", help="ignore nothing")
    ap.add_argument("--test-file", action="append", default=None, metavar="PATTERN",
                    help="a Test file: a program of the project every check runs after the "
                         "LLM's tests (repeatable; replaces the defaults: "
                         + ", ".join(DEFAULT_TEST_FILES) + ")")
    ap.add_argument("--no-test-files", action="store_true",
                    help="list no Test files (each language runs the program it finds)")
    ap.add_argument("--prompt-file", help="agent prompt (default: the GUI's combined prompt)")
    ap.add_argument("--no-login", action="store_true",
                    help="fresh browser without the saved profile (ChatGPT / Gemini only)")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--delete-chat", action="store_true", help="delete the chat when finished")
    ap.add_argument("--docker", action="store_true", help="run every build and test in Docker")
    ap.add_argument("--rounds", type=int, default=3, help="max rounds (default 3)")
    ap.add_argument("--retries", type=int, default=6, help="retries (default 6)")
    ap.add_argument("--lang", choices=["en", "zh"], default=DEFAULT_LANG,
                    help="language of the prompt and messages")
    return ap.parse_args(argv)


def cfg_from_args(args: argparse.Namespace) -> tuple[dict | None, str | None]:
    """
    Inputs: args (argparse.Namespace) - from parse_args.
    Output: (cfg, error) - as build_cfg, from the same defaults the GUI's form starts
    with: the combined prompt, the Ignore defaults for the root's languages (unless
    --ignore / --no-ignore), login on.
    """
    llm = LLM_ARGS[args.llm]
    if args.project and llm != "Claude":
        return None, "--project needs --llm claude."
    try:
        task = (Path(args.task_file).read_text(encoding="utf-8") if args.task_file
                else args.task or "")
        prompt = (Path(args.prompt_file).read_text(encoding="utf-8") if args.prompt_file
                  else default_prompt(args.lang))
    except OSError as exc:
        return None, f"Could not read {exc.filename}: {exc.strerror}"
    if args.no_ignore:
        ignore = list(args.ignore_add)
    elif args.ignore is not None:
        ignore = [*args.ignore, *args.ignore_add]
    else:
        ignore = [*default_ignore(input_kinds(args.root)), *args.ignore_add]
    cfg, error = build_cfg(
        llm, task, args.root, args.output, args.project or args.title, prompt,
        login=not args.no_login, headless=args.headless, delete_chat=args.delete_chat,
        rounds=args.rounds, retries=args.retries,
        mode=PROJECT_MODE if args.project else NORMAL_MODE, sync_s=args.sync,
        lang=args.lang, ignore_s=ignore, include_s=args.include, docker=args.docker,
        test_files_s=[] if args.no_test_files else args.test_file)
    if cfg is not None:
        cfg["local_url"], cfg["local_model"] = args.local_url, args.local_model
    return cfg, error


def main(argv=None) -> int:
    """
    Inputs: argv (list[str] | None) - command-line arguments.
    Output: int - exit code: 0 success, 1 not resolved / failed, 2 bad arguments,
    130 stopped (Ctrl+C or the browser window was closed).
    """
    args = parse_args(argv)
    cfg, error = cfg_from_args(args)
    if error:
        print(f"[Run] {error}", file=sys.stderr)
        return 2
    # The sessions write their logs to the relative folder "log/": work from the project
    # root, as the GUI does (every path in cfg is already absolute).
    os.chdir(PROJECT_ROOT)
    try:
        status, _ = asyncio.run(run_logged(cfg, source="cli"))
    except KeyboardInterrupt:
        return EXIT_CODES["stopped"]
    return EXIT_CODES.get(status, 1)


if __name__ == "__main__":
    sys.exit(main())