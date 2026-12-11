import asyncio
import ast
from abc import ABC, abstractmethod
from pathlib import Path
import json
from datetime import datetime
import hashlib
import uuid
import mimetypes
import traceback
import threading
import fnmatch
from collections.abc import Iterable
from local.script_manager import ScriptRegistry

import os
import shutil
import re
import socket
import subprocess
import sys
import pathspec
from urllib.parse import urlparse

from playwright.async_api import async_playwright

from local.reply_protocol import ReplyProtocol
from local.file_history import ASKED, SENT, FileHistory
from local import file_outline, table_helper
from llm.protocols.protocol_mixin import (BASE_AGENT_PROMPT, LAST_PART_NOTE, SKILL_SETUP_NOTE,
                                          WAIT_SIGNAL, reminder_prompt)
from agents.python_agent import PythonAgent
from agents.latex_agent import LatexAgent


# ----------------------------------------------------------------------
# Task checklist: the LLM's "### This is current task_checklist.json" window
# ----------------------------------------------------------------------
# Read from every reply the pipeline uses and kept in memory on the session
# (ChatSession.task_checklist); meta.json holds it as "checklist" (the current
# {task: status}) and "checklist_history" (one entry per update). No other file
# is written. The agents cannot import this module (it imports them), so they
# reach these helpers through their bot (bot.parse_checklist, bot.new_checklist)
# and ReplyProtocol.split_checklist.

# The checklist window's header, e.g. "### This is current task_checklist.json".
# Also accepted: "the current", "task checklist", no ".json", a trailing ":" or
# "###", and the JSON starting on the header line itself ("rest").
CHECKLIST_HEADER_RE = re.compile(
    r"^[ \t]*###[ \t]*(?:this[ \t]+is[ \t]+)?(?:the[ \t]+)?current[ \t]+"
    r"task[_ \t]?checklist(?:\.json)?[ \t]*:?(?P<rest>[^\r\n]*)$",
    re.IGNORECASE | re.MULTILINE,
)
# Opening fence of a code window (same rule as ReplyProtocol.FENCE_OPEN_RE).
_CHECKLIST_FENCE_RE = re.compile(r"^[ \t]{0,3}(?P<fence>`{3,}|~{3,})(?P<info>[^\r\n]*)$")

DONE, WORKING, TODO = "done", "working", "todo"
STATUS_ALIASES = {
    "done": DONE, "completed": DONE, "complete": DONE, "finished": DONE,
    "passed": DONE, "ok": DONE, "yes": DONE, "true": DONE,
    "working": WORKING, "in progress": WORKING, "inprogress": WORKING,
    "doing": WORKING, "ongoing": WORKING, "wip": WORKING, "started": WORKING,
    "todo": TODO, "to do": TODO, "pending": TODO, "not started": TODO,
    "open": TODO, "planned": TODO, "no": TODO, "false": TODO,
}


def normalize_status(value) -> str:
    """
    Inputs: value (str|bool|dict) - a checklist value as the LLM wrote it
    ("Done", "in-progress", True, {"status": "todo"}, ...).
    Output: str - "done", "working" or "todo" for known spellings; any other
    text is returned exactly as written, only stripped (it counts as not done),
    so names such as _project_config or multi_agent.py keep their underscores.
    """
    if isinstance(value, dict):
        value = value.get("status", "")
    if isinstance(value, bool):
        return DONE if value else TODO
    text = str(value).strip()
    key = re.sub(r"[-_]+", " ", text).strip().lower()
    return STATUS_ALIASES.get(key, text or TODO)


def _json_span(text: str, start: int) -> int:
    """
    Inputs: text (str); start (int) - index of a "{".
    Output: int - index just past the matching "}" (quotes of both kinds and
    backslash escapes are respected); len(text) if it is never closed.
    """
    depth, quote, i = 0, "", start
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return len(text)


def _header_rest(m: re.Match) -> str:
    """
    Inputs: m (re.Match) - a CHECKLIST_HEADER_RE match.
    Output: str - what followed the header on its line (the start of the JSON
    when the LLM wrote it there), without a trailing "###"; "" if nothing.
    """
    rest = m.group("rest").strip()
    if rest.endswith("###"):
        rest = rest[:-3].rstrip()
    return rest + "\n" if rest else ""


def _checklist_in_window(info: str, body: list[str], out: list[str]) -> str | None:
    """
    Inputs: info (str) - the opening fence's info string; body (list[str]) -
    the window's lines (with line endings); out (list[str]) - text kept so far
    (its last header line is removed when it belongs to this window).
    Output: str|None - the raw checklist text if this window is the task
    checklist, else None. The header may be the window's first line, on the
    fence line (```### This is current task_checklist.json) or the last line
    above the window (a Markdown heading); in the last two cases the window
    must hold a JSON object.
    """
    first = next((k for k, line in enumerate(body) if line.strip()), None)
    if first is not None:
        hm = CHECKLIST_HEADER_RE.match(body[first].rstrip("\r\n"))
        if hm:
            return _header_rest(hm) + "".join(body[first + 1:])

    looks_like_json = "".join(body).lstrip().startswith("{")
    if not looks_like_json:
        return None

    hm = CHECKLIST_HEADER_RE.match(info.strip())
    if hm:
        return _header_rest(hm) + "".join(body)

    k = len(out) - 1
    while k >= 0 and not out[k].strip():
        k -= 1
    if k >= 0:
        hm = CHECKLIST_HEADER_RE.match(out[k].rstrip("\r\n"))
        if hm:
            del out[k:]
            return _header_rest(hm) + "".join(body)
    return None


def split_checklist(text: str) -> tuple[str, str | None]:
    """
    Inputs: text (str) - raw LLM reply.
    Output: (rest, raw) - rest is the reply with every task-checklist window
    removed (so the code parser never sees it); raw is the text of the last
    checklist found (header removed, JSON not yet parsed), or None.
    Without any code fence in the reply, a bare header line followed by a
    {...} object is taken (and removed) instead.
    """
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    raw: str | None = None
    fenced = False
    i = 0
    while i < len(lines):
        m = _CHECKLIST_FENCE_RE.match(lines[i].rstrip("\r\n"))
        if not m or (m.group("fence")[0] == "`" and "`" in m.group("info")):
            out.append(lines[i])
            i += 1
            continue

        fenced = True
        fence = m.group("fence")
        closing = re.compile(
            r"^[ \t]{0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}[ \t]*$"
        )
        j = i + 1
        while j < len(lines) and not closing.match(lines[j].rstrip("\r\n")):
            j += 1
        body = lines[i + 1:j]
        found = _checklist_in_window(m.group("info"), body, out)
        if found is not None:
            raw = found
        else:
            # The checklist written at the end of a code window: cut it off,
            # so it never ends up inside the file.
            cut = next((k for k, line in enumerate(body)
                        if CHECKLIST_HEADER_RE.match(line.rstrip("\r\n"))), None)
            if cut is None:
                out.extend(lines[i:j + 1])
            else:
                hm = CHECKLIST_HEADER_RE.match(body[cut].rstrip("\r\n"))
                raw = _header_rest(hm) + "".join(body[cut + 1:])
                out.extend([lines[i], *body[:cut], *lines[j:j + 1]])
        i = j + 1

    if fenced:
        return "".join(out), raw

    m = CHECKLIST_HEADER_RE.search(text)
    if not m:
        return text, None
    brace = text.find("{", m.start("rest"))
    if brace < 0:
        return text[:m.start()] + text[m.end():], m.group("rest")
    end = _json_span(text, brace)
    return text[:m.start()] + text[end:], text[brace:end]


def parse_checklist(raw: str) -> tuple[dict[str, str] | None, str | None]:
    """
    Inputs: raw (str) - text from split_checklist().
    Output: (items, None) with items {task: "done"|"working"|"todo"} in the
    LLM's order, or (None, reason) when it is not a non-empty JSON object or
    a value is no known status (a list, a number, a sentence - e.g. a summary
    object {"files_modified": [...], "status": "..."} instead of task items).
    Single-quoted (Python-style) dicts are accepted too.
    """
    s = (raw or "").strip()
    brace = s.find("{")
    if brace < 0:
        return None, "the checklist window holds no JSON object"
    chunk = s[brace:_json_span(s, brace)]
    try:
        data = json.loads(chunk)
    except ValueError:
        try:
            data = ast.literal_eval(chunk)
        except (ValueError, SyntaxError) as e:
            return None, f"the checklist is not valid JSON ({e})"
    if not isinstance(data, dict) or not data:
        return None, 'the checklist must be a non-empty JSON object {"task": "status"}'
    items: dict[str, str] = {}
    bad: list[str] = []
    for k, v in data.items():
        key, status = str(k).strip(), normalize_status(v)
        if status not in (DONE, WORKING, TODO):
            shown = repr(v)
            bad.append(f'"{key}" = {shown[:40] + "..." if len(shown) > 40 else shown}')
        items[key] = status
    if bad:
        return None, (
            "every checklist value must be \"done\", \"working\" or \"todo\", but "
            + "; ".join(bad[:3]) + (f" (and {len(bad) - 3} more)" if len(bad) > 3 else "")
            + '; write one key per task item, e.g. {"task_1: add the CLI": "done", '
            '"task_2: its tests": "working"} - no lists or summary fields'
        )
    return items, None


class TaskChecklist:
    """
    The LLM's own task list for one run, kept in memory only. The newest
    checklist window replaces the list (items may be added or dropped mid-run);
    every update is added to self.history as a diff. on_change (the session's
    _write_session_meta) is called after every update, so meta.json's
    "checklist" and "checklist_history" are always current.
    """

    def __init__(self, on_change=None):
        """
        Inputs: on_change (callable|None) - called with no arguments after every
        update (ChatSession passes _write_session_meta).
        Output: None. Starts empty.
        """
        self.items: dict[str, str] = {}
        self.history: list[dict] = []
        self.received = False
        self.on_change = on_change

    def update(self, items: dict[str, str], round_no: int,
               exchange: int | None = None) -> dict:
        """
        Inputs: items (dict) - parsed checklist {task: status}; round_no (int) -
        the pipeline round (attempt) the reply belongs to; exchange (int|None) -
        the chat exchange number (history.jsonl "round"), which also counts the
        resend / fix replies of a round.
        Output: dict - the history entry {"round", "exchange", "time", "added":
        {task: status}, "removed": [task], "changed": {task: [old, new]}}. The
        list is replaced, the entry appended to self.history, then on_change is
        called (its errors are printed, never raised). Replaying the entries in
        order rebuilds every earlier state of the list.
        """
        old = self.items
        entry = {
            "round": round_no,
            "exchange": exchange,
            "time": datetime.now().isoformat(timespec="seconds"),
            "added": {k: v for k, v in items.items() if k not in old},
            "removed": [k for k in old if k not in items],
            "changed": {k: [old[k], v] for k, v in items.items()
                        if k in old and old[k] != v},
        }
        self.items = dict(items)
        self.received = True
        self.history.append(entry)
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception as e:
                print(f"[Checklist] Could not record the checklist: {e}")
        return entry

    def all_done(self) -> bool:
        """Inputs: none. Output: bool - the list is non-empty and every item is "done"."""
        return bool(self.items) and all(v == DONE for v in self.items.values())

    def not_done(self) -> list[str]:
        """Inputs: none. Output: list[str] - items whose status is not "done", in order."""
        return [k for k, v in self.items.items() if v != DONE]

    def counts(self) -> str:
        """Inputs: none. Output: str - e.g. "3/5 done"."""
        done = sum(v == DONE for v in self.items.values())
        return f"{done}/{len(self.items)} done"

    def as_json(self) -> str:
        """Inputs: none. Output: str - the current list as indented JSON."""
        return json.dumps(self.items, indent=2, ensure_ascii=False)


class ChatSession(ReplyProtocol, ABC):
    """
    Base class for browser-based LLM bots.

    Owns only the browser/session side: provider hooks, initialization,
    browser start-up (open_browser), file upload, overlays, shutdown. Pipelines
    live in:
        PythonAgent    (self.coding_agent)    - parse/apply/test + repair loop
        LatexAgent  (self.latex_agent)  - LaTeX document pipeline
        MarkdownAgent / TextAgent             - whole-file .md / .txt documents
    Logic shared by all of them is in ReplyProtocol.

    A session sets, besides its selectors: BASE_URL, HOST, CHAT_ID_RE and
    CHAT_URL_PATH (how a chat's address looks), DEFAULT_DEBUG_PORT and
    PROFILE_DIR_NAME (its persistent Chrome), and LOGIN_ALWAYS when the site has no
    guest mode.
    """

    PROJECT_FILE_EXTS: tuple | None = None   # None = allow everything
    # Text and code files the claude.ai and chatgpt.com project storages take.
    TEXT_PROJECT_EXTS = (".py", ".txt", ".md", ".json", ".csv", ".tex", ".cs", ".js",
                         ".java", ".go", ".rs", ".c", ".cpp", ".h", ".pdf")

    # Site of the session: BASE_URL is opened at start-up (START_URL when set), HOST
    # picks a tab already open on the site.
    BASE_URL: str = ""
    START_URL: str | None = None
    HOST: str = ""
    # True for sites with no guest mode: _initialize_provider waits for a sign-in
    # even when the session was made with login off.
    LOGIN_ALWAYS = False

    # The persistent Chrome (login mode): its debug port and its profile folder
    # ~/.config/<PROFILE_DIR_NAME>, used when the session gets no profile_dir.
    DEFAULT_DEBUG_PORT = 9222
    PROFILE_DIR_NAME = "playwright-chrome"
    # The template profile (ChatGPT's own): a session whose ~/.config/<PROFILE_DIR_NAME>
    # does not exist yet gets a copy of it the first time it starts Chrome
    # (_seed_profile), so it starts signed in wherever the template is. Every LLM then
    # has its own profile folder and Chrome, and two LLMs never lock each other out.
    TEMPLATE_PROFILE_DIR_NAME = "playwright-chrome"
    # Names (at any depth) left out of that copy: Chrome's lock files and caches,
    # which are rebuilt by themselves and make up most of a profile's size.
    PROFILE_SEED_SKIP = ("SingletonLock", "SingletonSocket", "SingletonCookie",
                         "lockfile", "Cache", "Code Cache", "GPUCache",
                         "CacheStorage", "ShaderCache", "GrShaderCache",
                         "DawnCache", "Crashpad")
    # File written into a finished copy; a profile folder without it is copied anew.
    SEED_MARK = ".seeded_from_template"

    # How a chat's address looks: CHAT_ID_RE finds the chat id in a URL path
    # (chat_id_from_url), CHAT_URL_PATH builds the path back from an id
    # ("/c/{id}"; chat_url_for). None = the session has no chat addresses.
    CHAT_ID_RE: re.Pattern | None = None
    CHAT_URL_PATH: str | None = None

    # Milliseconds to wait after opening a saved chat's URL (resume) before checking
    # where the page ended up. A deleted or inaccessible chat is redirected by the
    # site (to its home / new-chat page), sometimes only after the page has loaded
    # (a client-side redirect); checking too early would take the dead chat for a
    # resumed one, so no agent prompt would be sent. Used by _goto_and_check and
    # _resume_chat. Raise it on a slow connection.
    CHECK_REDIRECT_TIMEOUT_MS = 5000

    PAUSE_HOTKEYS_JS = r"""
        (() => {
        if (window.__pyHotkeys) return;
        window.__pyHotkeys = true;
        window.__pyPauseArmed = false;
        window.__pyPaused = false;

        const isEditable = (el) =>
            el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName));

        window.__pyRefreshBadge = () => {
            let b = document.getElementById('py-pause-badge');
            let msg = '';
            if (window.__pyPaused) msg = 'PAUSED (' + (window.__pyPauseReason || 'manual') +
            ') - edit the prompt, then press Ctrl+P to send';
            else if (window.__pyPauseArmed) msg = 'Pause armed - will stop before the next send';
            if (!msg) { if (b) b.remove(); return; }
            if (!b) {
            if (!document.body) return;
            b = document.createElement('div');
            b.id = 'py-pause-badge';
            b.style.cssText =
                'position:fixed;bottom:12px;left:12px;padding:8px 14px;' +
                'background:#b71c1c;color:#fff;border-radius:8px;z-index:999999;' +
                'font:12px monospace;box-shadow:0 2px 10px rgba(0,0,0,.4);';
            document.body.appendChild(b);
            }
            b.textContent = msg;
        };

        window.addEventListener('keydown', (e) => {
            if (e.repeat) return;

            // Ctrl+P: resume (and block the browser print dialog while armed/paused)
            if (e.ctrlKey && !e.shiftKey && !e.altKey && !e.metaKey && e.code === 'KeyP') {
            if (window.__pyPaused || window.__pyPauseArmed) {
                e.preventDefault();
                e.stopPropagation();
                window.__pyPaused = false;
                window.__pyPauseArmed = false;
                window.__pyRefreshBadge();
            }
            return;
            }

            // Shift+P outside text fields: toggle the armed state
            if (e.shiftKey && !e.ctrlKey && !e.altKey && !e.metaKey &&
                e.code === 'KeyP' && !isEditable(e.target)) {
            e.preventDefault();
            window.__pyPauseArmed = !window.__pyPauseArmed;
            window.__pyRefreshBadge();
            }
        }, true);
        })();
        """

    def __init__(
        self,
        headless: bool = False,
        agent_skill: str | None = None,
        chat_title: str | None = None,
        max_retries: int = 6,
        log_dir: str = "log",
        login: bool = False,
        profile_dir: str | Path | None = None,
        debug_port: int | None = None,
    ):
        """
        Inputs: headless (bool), agent_skill (str|None), chat_title (str|None),
        max_retries (int, repair attempts), log_dir (str, diff/metadata dir),
        login (bool) - True = persistent Chrome profile over CDP (keeps the sign-in),
        False = a fresh Chromium; profile_dir (str|Path|None) - that profile (None =
        ~/.config/<PROFILE_DIR_NAME>); debug_port (int|None) - its CDP port (None =
        DEFAULT_DEBUG_PORT).
        Output: None (configures the instance).
        """
        self.headless = headless
        self.login = bool(login)
        self.profile_dir = (Path(profile_dir) if profile_dir
                            else Path.home() / ".config" / self.PROFILE_DIR_NAME)
        # Only the default profile folder is seeded from the template (_seed_profile);
        # a profile_dir given by the caller is used as it is.
        self._seed_from_template = not profile_dir
        self.debug_port = debug_port if debug_port is not None else self.DEFAULT_DEBUG_PORT

        self.running = True
        self.initialized = False
        # The external action the run is waiting for, while it waits (None otherwise):
        # {"problem", "action", "since"}. The GUI shows it in the run's live-log panel.
        self.pending_external: dict | None = None

        self.playwright = None
        self.browser = None
        self.context = None
        self.page = None
        self.chrome_process = None             # the Chrome open_browser started (login mode)

        self.agent_skill = agent_skill
        self.chat_title = chat_title

        self.script_helper = ScriptRegistry()
        self.max_retries = max_retries
        self.log_dir = log_dir
        self.print_llm_response = True
        self.pause_sound = True                      # beep when a pause starts
        self._pending_pause_reason: str | None = None  # set by request_pause_before_next_send()

        self._coding_agent: PythonAgent | None = None
        self._latex_agent: LatexAgent | None = None

        # Logs (see "Chat-history logging"): every chat title has one folder
        # log/<chat title>/ holding what all its sessions share (meta.json, the whole
        # history.jsonl) and one folder per session, <chat_start_time>_<task>/
        # (session_meta.json, file_history/, ...). Until the first run() places it there
        # (_name_session_dir) the session folder is log/<chat_start_time>/.
        self.chat_start_time = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.log_root = Path(log_dir)
        # Reserved (created) at once, so two sessions started in the same second never
        # share a folder: the second gets log/<time>_2/ (_reserve_session_dir).
        self.session_dir = self._reserve_session_dir(self.log_root, self.chat_start_time)
        self.log_dir = str(self.session_dir)   # the agents' log_dir (same folder)
        # Exchanges this session logged so far (its lines in the title's history.jsonl).
        # Only the count is kept: each exchange is appended once and not held in memory.
        self._history_rounds = 0
        self._history_marked = False           # this session's start line is in history.jsonl
        self.run_status: dict = {}             # current/last pipeline state, merged into meta.json
        # Result of the last delete_current_chat (meta.json "chat_delete"); None = no
        # delete was tried in this session.
        self.delete_status: dict | None = None
        # The Include list (local/ignore_rules.py syntax): the only files the LLM sees
        # (tree, pasted files, extra-file requests); None = every file not ignored.
        self.context_include: list[str] | None = None
        # The Ignore list (local/ignore_rules.py syntax); None = the agent's SKIP_DIRS.
        self.context_exclude: list[str] | None = None
        # The run's input files (relative to the working folder): sent in full with every prompt.
        self.context_files: list[str] = []
        # Every version of the files the LLM asks for or changes, and which versions were
        # sent to the chat (<session>/file_history/index.json).
        self.file_history = FileHistory(self.session_dir)
        # initialize() continued an earlier chat (its URL or the title's saved chat), so
        # the first message is a resume notice (agents/pipeline_agent.py _first_prompt).
        self.resumed = False
        # initialize(resume_url=...) must end up in that chat: it raises instead of going
        # on in another one (a later task of a GUI task chain).
        self.resume_required = False
        self._session_named = False            # run() gave the log folder its task name
        self._last_chat_url: str | None = None # chat URL at the last exchange
        # Replies the chat holds (see "Reply rounds"); read from the resume token the
        # first time it is needed while a page is open.
        self._round_idx = 0
        self._round_loaded = False
        self._round_finished = False           # the session called finish_round this send
        self.last_insert_method: str | None = None   # "chunked paste"
        # Every chat URL this run used, oldest first (remember_chat_url): a chat that
        # was full is replaced by a new one, and delete_current_chat deletes them all.
        # Also written to <session>/session_meta.json as "chat_urls".
        self.chat_urls: list[str] = []
        # What "### I need: session task / current task list / folder hierarchy" is
        # answered with (_need_blocks); set by the agent that runs the task.
        self.session_task: str | None = None
        # The task text this chat was last given (remember_task_text): meta.json
        # "last_task_text", and the resume token too, so a resumed chat can tell that
        # its task changed (previous_task_text).
        self.last_task_text: str | None = None
        self.task_list_provider = None         # () -> str | None (checklist JSON)
        self.folder_hierarchy_provider = None   # () -> str (the folder tree)
        # Whole tracebacks of the last check that were sent shortened ({"label", "text"});
        # the answer to "### I need: full traceback". Reset by the pipeline before a check.
        self.full_tracebacks: list[dict] = []
        # The running pipeline's task checklist (new_checklist); in meta.json as
        # "checklist" and "checklist_history". None before a pipeline starts one.
        self.task_checklist: TaskChecklist | None = None
        self._install_chat_logging()

    def _tag(self) -> str:
        """Inputs: none. Output: str - log prefix: the class name without "Session"."""
        return self.__class__.__name__.removesuffix("Session")

    @staticmethod
    def _url_path(url: str | None) -> str:
        """Inputs: url (str|None). Output: str - its path without a trailing "/"."""
        return urlparse(url or "").path.rstrip("/")


    # ------------------------------------------------------------------
    # Chat-history logging
    # ------------------------------------------------------------------

    # Layout of log/ (one folder per chat title):
    #   log/<chat title>/meta.json         what every session of the title shares: the
    #                                      resume token (urlid, urlids, round_idx,
    #                                      last_task_text, last_task_urlid), chat_title,
    #                                      bot, url, chat_urls, sessions, updated_at
    #   log/<chat title>/history.jsonl     every exchange of every session, oldest first:
    #                                      {"type": "session", "session", "time", "task"}
    #                                      opens each session, then one {"session",
    #                                      "round", "ask", "answer"} per exchange
    #   log/<chat title>/<time>_<task>/    one folder per session: session_meta.json,
    #                                      file_history/, docker/, console.log, run.json
    # The title folder is deleted as a whole, never one session of it.
    TITLE_META_NAME = "meta.json"
    SESSION_META_NAME = "session_meta.json"
    HISTORY_NAME = "history.jsonl"
    UNTITLED_PREFIX = "untitled_"

    @classmethod
    def title_folder_name(cls, title: str | None) -> str:
        """
        Inputs: title (str|None) - a chat title.
        Output: str - its folder name under log/: the title with every character a
        folder name cannot hold on Linux / Windows (<>:"/\\|?* and control characters)
        made "_", trailing dots / spaces dropped; "" for no title.
        """
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (title or "").strip())
        return name.rstrip(". ")

    def title_dir_for(self, title: str | None = None) -> Path:
        """
        Inputs: title (str|None) - a chat title (None = self.chat_title).
        Output: Path - log/<title folder>/ (title_folder_name); a session without any
        title gets log/untitled_<chat_start_time>/ of its own.
        """
        name = self.title_folder_name(title if title is not None else self.chat_title)
        return self.log_root / (name or f"{self.UNTITLED_PREFIX}{self.chat_start_time}")

    @property
    def title_dir(self) -> Path:
        """Inputs: none. Output: Path - log/<chat title>/ of this session (title_dir_for)."""
        return self.title_dir_for()

    @property
    def history_path(self) -> Path:
        """
        Inputs: none.
        Output: Path - log/<chat title>/history.jsonl, shared by every session of the
        title: one JSON object per line (JSON Lines), a {"type": "session"} line where
        each session starts, then {"session", "round", "ask", "answer"} per exchange.
        """
        return self.title_dir / self.HISTORY_NAME

    @property
    def session_meta_path(self) -> Path:
        """Inputs: none. Output: Path - log/<chat title>/<time>_<task>/session_meta.json."""
        return self.session_dir / self.SESSION_META_NAME

    @property
    def title_meta_path(self) -> Path:
        """Inputs: none. Output: Path - log/<chat title>/meta.json (shared by the title)."""
        return self.title_dir / self.TITLE_META_NAME

    def default_chat_title(self, folder: str | Path | None) -> str | None:
        """
        Inputs: folder (str|Path|None) - the run's project folder.
        Output: str|None - "[<class> autobot]: <folder name>", the title a run without
        one gets (the same one PipelineAgent._start_session gives); None without a folder.
        """
        try:
            name = Path(folder).expanduser().resolve().name if folder else ""
        except OSError:
            name = Path(str(folder)).name
        return f"[{self.__class__.__name__} autobot]: {name}" if name else None

    # Characters of the task kept in a run's log folder name (log_folder_name).
    LOG_NAME_TASK_CHARS = 10

    @classmethod
    def log_folder_name(cls, start_time: str, task: str | None) -> str:
        """
        Inputs: start_time (str) - "YYYYMMDD_HHMMSS"; task (str | None) - the run's task.
        Output: str - the run's log folder name, "<start_time>_<task>". In the task,
        every run of characters that are not letters, digits, "_" or "-" (spaces,
        "/", ":", line breaks ...) becomes one "_"; a task longer than
        LOG_NAME_TASK_CHARS keeps its first LOG_NAME_TASK_CHARS characters followed
        by "_and_more". No task (e.g. a project sync): start_time alone.
        """
        slug = re.sub(r"[^\w\-]+", "_", (task or "").strip()).strip("_")
        if len(slug) > cls.LOG_NAME_TASK_CHARS:
            slug = slug[:cls.LOG_NAME_TASK_CHARS].rstrip("_") + "_and_more"
        return f"{start_time}_{slug}" if slug else start_time

    @staticmethod
    def _reserve_session_dir(root: Path, start_time: str) -> Path:
        """
        Inputs: root (Path) - the log folder; start_time (str) - "YYYYMMDD_HHMMSS".
        Output: Path - a NEW, empty folder root/<start_time>/ for this session, created
        here: when another session (in this process or another one) already has that
        name, root/<start_time>_2/, _3, ... (mkdir without exist_ok is atomic, so two
        sessions can never get the same one). When it cannot be created (read-only
        folder), root/<start_time> as before - the first write then reports the error.
        """
        name, n = start_time, 1
        while n < 1000:
            path = root / name
            try:
                path.mkdir(parents=True, exist_ok=False)
                return path
            except FileExistsError:
                n += 1
                name = f"{start_time}_{n}"
            except OSError:
                break
        return root / start_time

    def _name_session_dir(self, task: str | None) -> None:
        """
        Inputs: task (str | None) - the run's task.
        Output: None. Once per session (its first run, or the first meta write of a
        session that has none, e.g. a project sync): moves the log folder from
        log/<time>/ into its title folder, log/<chat title>/<time>_<task>/
        (title_dir, log_folder_name; "_2", "_3" ... added when that name is taken) and
        points session_dir, log_dir and the file history at it. Nothing changes when the
        folder cannot be moved (the error is printed, never raised).
        """
        if self._session_named:
            return
        self._session_named = True
        name = self.log_folder_name(self.chat_start_time, task)
        parent = self.title_dir
        old, new = self.session_dir, parent / name
        if new == old:
            return
        n = 2
        while new.exists():
            new, n = parent / f"{name}_{n}", n + 1
        try:
            new.parent.mkdir(parents=True, exist_ok=True)
            if old.exists():
                old.rename(new)
        except OSError as e:
            print(f"[Log] Could not move {old} to {new}: {e}; keeping {old}.")
            return
        self.session_dir = new
        self.log_dir = str(new)
        self.file_history.dir = new / "file_history"
        self.file_history.index_path = self.file_history.dir / "index.json"
        print(f"[Log] Run folder: {new}")

    def _install_chat_logging(self) -> None:
        """
        Inputs: none.
        Output: None. Wraps this instance's send_prompt (the provider's
        implementation) so every prompt/answer pair is logged and counted as a
        round, without touching the provider subclasses. A provider that reads
        replies by position calls finish_round itself; for any other, the round
        is counted here (round_idx + 1). The composer cap is enforced here too, for
        every session: a prompt over COMPOSER_MAX_CHARS goes to send_capped, which
        sends each part through this same wrapper (with _capping set), so every part
        is logged once and the whole prompt is never logged on top.
        """
        original_send_prompt = self.send_prompt

        async def logged_send_prompt(prompt_text: str) -> str:
            """
            Inputs: prompt_text (str).
            Output: str - the raw answer (also logged); for a prompt over the cap, the
            answer to its last part (send_capped).
            """
            if not self._capping and len(prompt_text) > self.COMPOSER_MAX_CHARS:
                return await self.send_capped(prompt_text)
            self._round_finished = False
            answer = await original_send_prompt(prompt_text)
            if not self._round_finished:
                self.finish_round(self.round_idx)
            self._log_exchange(prompt_text, answer)
            return answer

        self.send_prompt = logged_send_prompt

    @staticmethod
    def _atomic_write_json(path: Path, data) -> None:
        """
        Inputs: path (Path); data (JSON-serializable).
        Output: None. Writes via a temp file + replace so a crash never
        leaves a half-written JSON file.
        """
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(data, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        tmp.replace(path)

    def _session_meta(self) -> dict:
        """
        Inputs: none.
        Output: dict - the content of log/<chat title>/<time>_<task>/session_meta.json:
        session fields (start time, session folder, round_idx, this session's chat URLs
        and "exchanges", its lines in the title's history.jsonl) plus the pipeline
        state from run_status ("pipeline", "status" - "running" while a run is
        going, then "success"/"fail" - "error" on failure, ...), and "chat_delete" (the
        last delete_current_chat result: url, deleted, verified, error, at) once a
        delete was tried. The files the LLM asked for or changed, and which versions
        were sent, are in <session>/file_history/index.json (local/file_history.py).
        What every session of the title shares (resume token, title, bot, every chat
        URL) is in log/<chat title>/meta.json (_write_title_meta).
        Once a pipeline started a task checklist (new_checklist): "checklist" (the
        current {task: status}) and "checklist_history" (every update, as a diff).
        "last_task_text": the task text the chat was last given (remember_task_text),
        once there is one.
        The URL is the one seen at the last exchange, so deleting the chat
        afterwards does not overwrite it.
        """
        url = self._last_chat_url
        if url is None and self.page and not self.page.is_closed():
            url = self.page.url

        meta = {
            "chat_start_time": self.chat_start_time,
            "session": Path(self.session_dir).name,
            "round_idx": self._round_idx,
            "exchanges": self._history_rounds,
            "url": url,
            "chat_urls": list(self.chat_urls),
        }
        meta.update(self.run_status)
        if self.task_checklist is not None:
            meta["checklist"] = dict(self.task_checklist.items)
            meta["checklist_history"] = list(self.task_checklist.history)
        if self.delete_status is not None:
            meta["chat_delete"] = self.delete_status
        if self.last_task_text:
            meta["last_task_text"] = self.last_task_text
        return meta

    def _write_session_meta(self) -> None:
        """
        Inputs: none.
        Output: None. Writes <session>/session_meta.json (creating the folder) and the
        shared log/<chat title>/meta.json (_write_title_meta). A session not placed in
        its title folder yet is placed first (_name_session_dir, with the run's task);
        a session that never ran anything (no run status, no exchange: a helper bot that
        only deletes chats) writes nothing, so it leaves no log folder behind. Errors
        are printed, never raised.
        """
        if not self._session_named:
            if not self.run_status and not self._history_rounds:
                return
            self._name_session_dir(self.run_status.get("task"))
        try:
            self.session_dir.mkdir(parents=True, exist_ok=True)
            self._atomic_write_json(self.session_meta_path, self._session_meta())
        except (OSError, TypeError, ValueError) as e:
            print(f"[Log] Could not write session_meta.json: {e}")
        self._write_title_meta()

    def _read_title_meta(self, title: str | None = None) -> dict:
        """
        Inputs: title (str|None) - a chat title (None = self.chat_title).
        Output: dict - log/<title>/meta.json; {} when there is none or it cannot be read.
        """
        try:
            data = json.loads((self.title_dir_for(title) / self.TITLE_META_NAME)
                              .read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def last_exchange(self) -> dict | None:
        """
        Inputs: none.
        Output: dict | None - the last exchange {"session", "round", "ask", "answer"} of
        the title's history.jsonl (any session; the "session" start lines are
        skipped); None when there is none or the file cannot be read.
        """
        try:
            lines = self.history_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return None
        for line in reversed(lines):
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue                       # a line cut off by a crash
            if isinstance(entry, dict) and entry.get("type") != "session" and "answer" in entry:
                return entry
        return None

    def unapplied_last_reply(self) -> dict | None:
        """
        Inputs: none.
        Output: dict | None - the title's last exchange (last_exchange) when its reply
        was never marked applied (the title's meta.json "last_applied" names another
        exchange): the chat was left between receiving the reply and applying it, or
        while applying it. None when it was applied, or there is none.
        """
        last = self.last_exchange()
        if not last:
            return None
        done = self._read_title_meta().get("last_applied") or {}
        if done.get("session") == last.get("session") and done.get("round") == last.get("round"):
            return None
        return last

    def mark_reply_applied(self, session: str | None = None, rnd: int | None = None) -> None:
        """
        Inputs: session (str|None), rnd (int|None) - the exchange whose reply was just
        applied (None = this session's latest one).
        Output: None. Writes it to the title's meta.json as "last_applied" {"session",
        "round"} (other keys kept), so a resumed chat knows whether its last reply still
        has to be applied (unapplied_last_reply). Errors are printed, never raised.
        """
        try:
            meta = self._read_title_meta()
            meta["last_applied"] = {
                "session": session or Path(self.session_dir).name,
                "round": self._history_rounds if rnd is None else rnd}
            self.title_dir.mkdir(parents=True, exist_ok=True)
            self._atomic_write_json(self.title_meta_path, meta)
        except (OSError, TypeError, ValueError) as e:
            print(f"[Log] Could not record the applied reply: {e}")

    def _write_title_meta(self) -> None:
        """
        Inputs: none.
        Output: None. Merges what every session of the title shares into
        log/<chat title>/meta.json, other keys (the resume token's) kept: "chat_title",
        "bot", "url" (the chat at the last exchange), "chat_urls" (every chat any session
        of the title used, oldest first), "sessions" (the session folders, oldest first)
        and "updated_at". Written atomically; errors are printed, never raised.
        """
        try:
            meta = self._read_title_meta()
            meta["chat_title"] = self.chat_title
            meta["bot"] = self.__class__.__name__
            url = self._last_chat_url
            if url:
                meta["url"] = url
            old = meta.get("chat_urls") if isinstance(meta.get("chat_urls"), list) else []
            meta["chat_urls"] = list(dict.fromkeys([*old, *self.chat_urls]))
            sessions = meta.get("sessions") if isinstance(meta.get("sessions"), list) else []
            name = Path(self.session_dir).name
            meta["sessions"] = sessions if name in sessions else [*sessions, name]
            meta["updated_at"] = datetime.now().isoformat(timespec="seconds")
            self.title_dir.mkdir(parents=True, exist_ok=True)
            self._atomic_write_json(self.title_meta_path, meta)
        except (OSError, TypeError, ValueError) as e:
            print(f"[Log] Could not write the title's meta.json: {e}")

    # The checklist parser, for the agents (they cannot import this module).
    parse_checklist = staticmethod(parse_checklist)

    def new_checklist(self) -> TaskChecklist:
        """
        Inputs: none.
        Output: TaskChecklist - a new, empty checklist for the pipeline that is
        starting, kept in self.task_checklist (replacing an earlier run's). Every
        update rewrites meta.json at once (on_change = _write_session_meta).
        """
        self.task_checklist = TaskChecklist(on_change=self._write_session_meta)
        return self.task_checklist

    def _log_exchange(self, prompt: str, answer: str) -> None:
        """
        Inputs: prompt (str) - text sent; answer (str) - raw reply.
        Output: None. Appends this one exchange, {"session", "round", "ask", "answer"},
        as a single line to the title's log/<chat title>/history.jsonl (earlier rounds
        are neither kept in memory nor rewritten); the session's first exchange is
        preceded by its start line {"type": "session", "session", "time", "task"}, so
        the GUI can show where each session begins. Then rewrites the session's and the
        title's meta. A crash while writing can only cut off this last line. Logging
        errors are printed, never raised.
        """
        if not self._session_named:
            self._name_session_dir(self.run_status.get("task"))
        self._history_rounds += 1
        session = Path(self.session_dir).name
        entry = {"session": session, "round": self._history_rounds,
                 "ask": prompt, "answer": answer}

        if self.page and not self.page.is_closed():
            self._last_chat_url = self.page.url
            self.remember_chat_url(self.page.url, write=False)   # meta is written below

        try:
            self.title_dir.mkdir(parents=True, exist_ok=True)
            with self.history_path.open("a", encoding="utf-8") as f:
                if not self._history_marked:
                    start = {"type": "session", "session": session,
                             "time": self.chat_start_time,
                             "task": self.run_status.get("task")}
                    f.write(json.dumps(start, ensure_ascii=False) + "\n")
                    self._history_marked = True
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except (OSError, TypeError, ValueError) as e:
            print(f"[Log] Could not write chat history: {e}")
        self._write_session_meta()

    # ------------------------------------------------------------------
    # Reply rounds: tell each reply apart by its position in the chat
    # ------------------------------------------------------------------
    # round_idx = how many replies the chat already holds, which is also the
    # 0-based index of the reply the next prompt gets. A provider's send_prompt
    # picks that index with reply_slot() before sending, waits for exactly that
    # reply with wait_nth() (never the last one on the page, which can be an
    # older reply while the new one is still being written) and ends with
    # finish_round(index). round_idx is kept in <session>/session_meta.json and in the
    # resume token log/<chat title>/meta.json, so a resumed chat goes on
    # counting where it stopped.

    # Seconds reply_slot() waits for an opened chat to show all the replies round_idx
    # says it has (the page may still be loading older turns), before it trusts the page.
    REPLY_SETTLE_SEC = 15
    REPLY_POLL_SEC = 0.5          # how often the wait helpers look at the page
    # Seconds every session waits after a reply's Copy button has appeared, before
    # it clicks it: the site finishes rendering the reply (and wiring the button)
    # first, so the copy gets the whole, final text. Set per class or per bot.
    COPY_SETTLE_SEC = 3

    async def settle_before_copy(self, what: str = "reply") -> None:
        """
        Inputs: what (str) - name used in the log line.
        Output: None. Waits COPY_SETTLE_SEC (nothing when it is 0 or less), then
        checks the session is still running. Every session calls it right before it
        clicks a reply's Copy button (copy_with_button).
        """
        if self.COPY_SETTLE_SEC > 0:
            print(f"[Round] Copy button of the {what} is there; waiting "
                  f"{self.COPY_SETTLE_SEC:g}s before clicking it.")
            await asyncio.sleep(self.COPY_SETTLE_SEC)
        self.ensure_running()

    async def copy_with_button(self, button, what: str = "reply") -> str:
        """
        Inputs: button (Locator) - a reply's (or code block's) Copy button; what (str)
        - name used in the log.
        Output: str - what the button put on the clipboard, stripped (read_clipboard:
        this tab's copy capture); "" when it gave nothing or could not be clicked.
        Grants the clipboard permissions, clears this tab's copy, scrolls to and hovers
        the button, waits COPY_SETTLE_SEC (settle_before_copy), clicks it without
        needing focus (click_unfocused), then reads the copy for up to 5 s. Raises
        only when the session stops (ensure_running).
        """
        try:
            await self.page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        except Exception:
            pass
        try:
            await self.page.evaluate("navigator.clipboard.writeText('')")
        except Exception:
            pass
        try:
            await button.scroll_into_view_if_needed(timeout=5000)
            await button.hover(timeout=5000)
        except Exception:
            pass
        await self.settle_before_copy(what)
        await self.ensure_focus(force=True)  # the clipboard API needs a focused page
        if not await self.click_unfocused(button):
            return ""
        for _ in range(50):
            text = (await self.read_clipboard()).strip()
            if text:
                return text
            await asyncio.sleep(0.1)
        return ""

    @property
    def round_idx(self) -> int:
        """
        Inputs: none.
        Output: int - replies this chat already holds (the 0-based index of the next
        reply). Read from the resume token once, the first time it is needed while a
        page is open (see _load_round_idx); 0 for a new chat.
        """
        if not self._round_loaded:
            self._load_round_idx()
        return self._round_idx

    def _token_path(self, chat_title: str | None = None) -> Path | None:
        """
        Inputs: chat_title (str|None) - None = self.chat_title.
        Output: Path | None - log/<chat title>/meta.json, the title's shared meta, which
        holds the resume token (written by _save_chat_token and read by _resume_chat);
        None when there is no chat title.
        """
        title = chat_title or self.chat_title
        return self.title_dir_for(title) / self.TITLE_META_NAME if title else None

    def _read_token(self, chat_title: str | None = None) -> dict:
        """
        Inputs: chat_title (str|None) - None = self.chat_title.
        Output: dict - the resume token's content (the title's meta.json); {} when there
        is none or it cannot be read. A token of the older layout,
        log/<raw chat title>/meta.json, is read when the title folder has none.
        """
        path = self._token_path(chat_title)
        if path is None:
            return {}
        if not path.is_file():
            legacy = self.log_root / (chat_title or self.chat_title) / self.TITLE_META_NAME
            if legacy == path or not legacy.is_file():
                return {}
            path = legacy
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _token_is_this_chat(self, token: dict) -> bool:
        """
        Inputs: token (dict) - the resume token's content.
        Output: bool - True when its "urlid" is one of the current page URL's path
        parts, i.e. the page shows the chat the token belongs to.
        """
        urlid = str(token.get("urlid") or "")
        if not urlid or self.page is None or self.page.is_closed():
            return False
        return urlid in urlparse(self.page.url).path.split("/")

    def _load_round_idx(self) -> None:
        """
        Inputs: none.
        Output: None. Sets round_idx once a page is open: the token's "round_idx" when
        the page shows the token's chat (a resumed chat), else 0 (a new chat, or a chat
        opened from a URL the token does not know - reply_slot() then trusts the page).
        Does nothing while no page is open.
        """
        if self.page is None or self.page.is_closed():
            return
        self._round_loaded, self._round_idx = True, 0
        token = self._read_token()
        if self._token_is_this_chat(token):
            try:
                self._round_idx = max(int(token.get("round_idx") or 0), 0)
            except (TypeError, ValueError):
                self._round_idx = 0
            print(f"[Round] Resumed chat: {self._round_idx} reply(s) so far.")

    def _save_round_idx(self) -> None:
        """
        Inputs: none.
        Output: None. Writes round_idx into the resume token (other keys kept, written
        atomically) when the token belongs to the chat on the page. Errors are printed,
        never raised.
        """
        path, token = self._token_path(), self._read_token()
        if path is None or not self._token_is_this_chat(token):
            return
        token["round_idx"] = self._round_idx
        try:
            self._atomic_write_json(path, token)
        except OSError as exc:
            print(f"[Round] Could not save round_idx: {exc}")

    def finish_round(self, index: int) -> None:
        """
        Inputs: index (int) - 0-based index of the reply just read.
        Output: None. round_idx becomes index + 1 and is saved in the resume token
        (<session>/session_meta.json gets it when the exchange is logged right after).
        """
        self._round_loaded, self._round_idx = True, index + 1
        self._round_finished = True
        self._save_round_idx()

    async def _count(self, selector: str) -> int:
        """
        Inputs: selector (str). Output: int - elements matching it (0 if the page
        cannot be read).
        """
        try:
            return await self.page.locator(selector).count()
        except Exception:
            return 0

    async def reply_slot(self, selector: str, what: str = "reply") -> int:
        """
        Inputs: selector (str) - matches one element per reply (or per reply's Copy
        button); what (str) - name used in the log.
        Output: int - the 0-based index the reply to the prompt about to be sent will
        have. Normally round_idx; when the page shows fewer replies it waits up to
        REPLY_SETTLE_SEC for older ones to load. If the count still differs (a reply
        that failed without a Copy button, a message typed by hand, a chat opened from
        a URL), the page count is used and the difference is logged: then the index
        can never point at a reply that is already there.
        """
        want = self.round_idx
        n = await self._count(selector)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.REPLY_SETTLE_SEC
        while n < want and loop.time() < deadline:
            await asyncio.sleep(self.REPLY_POLL_SEC)
            n = await self._count(selector)
        if n != want:
            print(f"[Round] The page shows {n} {what}(s) but round_idx is {want}; "
                  f"continuing from the page: this reply is #{n + 1}.")
        return n

    async def wait_nth(self, selector: str, index: int, timeout_ms: int,
                       what: str = "reply"):
        """
        Inputs: selector (str); index (int) - 0-based; timeout_ms (int) - most time to
        wait; what (str) - name used in the error.
        Output: Locator - page.locator(selector).nth(index) once it is in the page.
        Raises RuntimeError after timeout_ms, or as soon as the session stops.
        """
        loc = self.page.locator(selector).nth(index)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_ms / 1000
        while True:
            self.ensure_running()
            try:
                if await loc.count():
                    return loc
            except Exception:
                pass
            if loop.time() > deadline:
                raise RuntimeError(f"Timed out after {timeout_ms / 1000:.0f}s waiting for "
                                   f"{what} #{index + 1} ({selector}).")
            await asyncio.sleep(self.REPLY_POLL_SEC)

    async def _generating(self) -> bool:
        """
        Inputs: none. Output: bool - a STOP_BUTTON_SELECTORS button is visible (the
        site is still writing a reply). Every wait loop polls this, so it also checks
        (at most every KEEP_VISIBLE_CHECK_SEC) that the page is still drawn
        (keep_visible): a window minimized meanwhile is parked again.
        """
        await self.keep_visible()
        for selector in getattr(self, "STOP_BUTTON_SELECTORS", []):
            try:
                loc = self.page.locator(selector)
                for i in range(min(await loc.count(), 5)):
                    if await loc.nth(i).is_visible():
                        return True
            except Exception:
                continue
        return False

    async def wait_not_generating(self, timeout_ms: int, appear_ms: int = 0) -> None:
        """
        Inputs: timeout_ms (int) - most time to wait for generation to end; appear_ms
        (int) - first give a stop button this long to show up (0 = do not wait for it).
        Output: None. Returns once no stop button is visible; after timeout_ms it only
        prints a warning (the caller's own checks decide what happens next).
        """
        loop = asyncio.get_running_loop()
        appear_end = loop.time() + appear_ms / 1000
        while loop.time() < appear_end and not await self._generating():
            await asyncio.sleep(self.REPLY_POLL_SEC)
        deadline = loop.time() + timeout_ms / 1000
        while await self._generating():
            self.ensure_running()
            if loop.time() > deadline:
                print(f"[Round] Still generating after {timeout_ms / 1000:.0f}s.")
                return
            await asyncio.sleep(self.REPLY_POLL_SEC)

    # ------------------------------------------------------------------
    # One rule for every session: when a prompt counts as sent, and when a
    # reply counts as done
    # ------------------------------------------------------------------
    # Shared send (submit_prompt): the same attempts and waits for every session.
    SEND_ATTEMPTS = 3           # tries before giving up (each one checked first)
    SEND_BUTTON_WAIT_SEC = 5    # look for an enabled Send button (all selectors together)
    SEND_CONFIRM_SEC = 30       # wait for proof that the prompt went out
    SEND_RECHECK_SEC = 2        # before a retry: did the last attempt go out late?
    PRE_SEND_WAIT_SEC = 5       # after the whole prompt is pasted: wait before Send
    SEND_BUTTON_SELECTORS: list[str] = []

    async def wait_prompt_sent(self, composer, timeout_sec: float | None = None,
                               also=None, blocked=None, what: str = "prompt") -> str:
        """
        Inputs: composer (Locator) - the prompt box the prompt was just sent from;
        timeout_sec (float|None) - most time to wait (None = SEND_CONFIRM_SEC);
        also (list[tuple[str, async callable -> bool]]|None) - further proofs, each
        with a name for the log, checked in order AFTER the composer (a Stop button,
        a new turn, ...); blocked (async callable|None) - called on every check while
        the prompt is not sent yet; it raises to stop the wait (e.g. a limit banner);
        what (str) - name used in the error.
        Output: str - the proof seen first: "composer empty" (always checked first),
        else the name of the first `also` check that returned True. Checked every
        REPLY_POLL_SEC. Raises RuntimeError after timeout_sec (the prompt is still in
        the composer), whatever `blocked` raises, or when the session stops.
        """
        timeout_sec = self.SEND_CONFIRM_SEC if timeout_sec is None else timeout_sec
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_sec
        while True:
            self.ensure_running()
            if not await self._composer_text(composer):
                return "composer empty"
            for name, check in also or ():
                try:
                    if await check():
                        return name
                except Exception:
                    pass
            if blocked is not None:
                await blocked()
            if loop.time() >= deadline:
                raise RuntimeError(
                    f"{self._tag()} {what} was not sent: it is still in the composer "
                    f"after {timeout_sec:g}s.")
            await asyncio.sleep(self.REPLY_POLL_SEC)

    async def _button_ready(self, button) -> bool:
        """
        Inputs: button (Locator) - a visible Send button candidate.
        Output: bool - True when it can be clicked (not aria-disabled, enabled).
        Sessions with another "disabled" marker override this.
        """
        if await button.get_attribute("aria-disabled") == "true":
            return False
        return await button.is_enabled()

    async def find_send_button(self, timeout_sec: float | None = None):
        """
        Inputs: timeout_sec (float|None) - how long to look (None = SEND_BUTTON_WAIT_SEC).
        Output: Locator | None - the last visible, ready Send button. EVERY selector
        of SEND_BUTTON_SELECTORS is checked on each poll (every 0.25 s), in order,
        so the whole list shares one timeout. None when none shows up in time.
        """
        timeout = self.SEND_BUTTON_WAIT_SEC if timeout_sec is None else timeout_sec
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            self.ensure_running()
            for selector in self.SEND_BUTTON_SELECTORS:
                try:
                    button = self.page.locator(f"{selector} >> visible=true").last
                    if await button.count() and await self._button_ready(button):
                        return button
                except Exception:
                    continue
            if loop.time() >= deadline:
                return None
            await asyncio.sleep(0.25)

    async def _click_send_button(self, button) -> str | None:
        """
        Inputs: button (Locator) - a ready Send button.
        Output: str | None - "click" or "js click" when clicked, None when both fail.
        """
        try:
            await button.click(timeout=5000)
            return "click"
        except Exception:
            try:
                await button.evaluate("b => b.click()")
                return "js click"
            except Exception:
                return None

    async def _nudge_composer(self, composer) -> None:
        """
        Inputs: composer (Locator). Output: None. Hook to make the site register the
        pasted text (e.g. a key press) when no Send button appears; default: nothing.
        """
        return None

    async def _confirm_sent(self, composer, timeout_sec: float, also, blocked,
                            what: str) -> str | None:
        """
        Inputs: as wait_prompt_sent.
        Output: str | None - the proof seen (wait_prompt_sent), or None when the plain
        timeout passed. Any other error (a limit banner, a stopped session, a
        RuntimeError subclass such as ContextWindowFull) is raised as is.
        """
        try:
            return await self.wait_prompt_sent(composer, timeout_sec, also=also,
                                               blocked=blocked, what=what)
        except RuntimeError as exc:
            if type(exc) is not RuntimeError:
                raise
            self.ensure_running()          # raises if the session stopped
            if blocked is not None:
                await blocked()            # raises if a banner explains the failure
            return None

    async def submit_prompt(self, composer, also=None, blocked=None,
                            what: str = "prompt") -> str:
        """
        Inputs: composer (Locator) - the prompt box, already holding the prompt;
        also, blocked - extra proofs / blocker check, passed to wait_prompt_sent;
        what (str) - name used in the log and error.
        Output: str - the proof the prompt went out. Up to SEND_ATTEMPTS attempts,
        each: find a Send button (SEND_BUTTON_WAIT_SEC, all selectors together;
        nudge the composer and look once more if none), click it, else press Enter;
        then wait SEND_CONFIRM_SEC for proof. First waits PRE_SEND_WAIT_SEC (the
        prompt is already pasted). Before a retry, re-checks for
        SEND_RECHECK_SEC whether the last attempt went out late, so a prompt is never
        sent twice. Raises RuntimeError after the last failed attempt.
        """
        tag = self._tag()
        if self.PRE_SEND_WAIT_SEC > 0:          # let the site take in the pasted text
            print(f"[{tag}] Prompt pasted; waiting {self.PRE_SEND_WAIT_SEC:g}s before Send.")
            await asyncio.sleep(self.PRE_SEND_WAIT_SEC)
            self.ensure_running()
        for attempt in range(1, self.SEND_ATTEMPTS + 1):
            if attempt > 1:
                how = await self._confirm_sent(composer, self.SEND_RECHECK_SEC,
                                               also, blocked, what)
                if how:
                    print(f"[{tag}] Prompt went out late ({how}).")
                    return how
                await self._nudge_composer(composer)

            button = await self.find_send_button()
            if button is None:
                await self._nudge_composer(composer)
                button = await self.find_send_button(timeout_sec=1)

            via = await self._click_send_button(button) if button is not None else None
            if via is None:
                try:
                    await composer.focus()
                except Exception:
                    pass
                await composer.press("Enter")
                via = "Enter"

            how = await self._confirm_sent(composer, self.SEND_CONFIRM_SEC,
                                           also, blocked, what)
            if how:
                print(f"[{tag}] Prompt sent ({via}; {how}).")
                return how
            print(f"[{tag}] Send attempt {attempt}/{self.SEND_ATTEMPTS} ({via}) "
                  "did not go out.")

        raise RuntimeError(
            f"{tag} did not send the {what} after {self.SEND_ATTEMPTS} attempts "
            f"(Send button wait {self.SEND_BUTTON_WAIT_SEC}s, confirm wait "
            f"{self.SEND_CONFIRM_SEC}s each). Current URL: {self.page.url}")

    async def wait_reply_done(self, copy_button, timeout_ms: int, appear_ms: int = 0,
                              what: str = "reply") -> None:
        """
        Inputs: copy_button (Locator) - the reply's OWN Copy button (a lazy locator,
        looked up again on every check); timeout_ms (int) - most time to wait;
        appear_ms (int) - first give a Stop button this long to show up (cut short
        as soon as the Copy button is there); what (str) - name used in the error.
        Output: None once, in the same check, no Stop button is visible
        (_generating) AND copy_button is in the page. Checked every REPLY_POLL_SEC.
        Raises RuntimeError after timeout_ms, saying which of the two was missing,
        or when the session stops.
        """
        async def copy_there() -> bool:
            """Inputs: none. Output: bool - copy_button is in the page."""
            try:
                return bool(await copy_button.count())
            except Exception:
                return False

        loop = asyncio.get_running_loop()
        appear_end = loop.time() + appear_ms / 1000
        while (loop.time() < appear_end and not await self._generating()
               and not await copy_there()):
            self.ensure_running()
            await asyncio.sleep(self.REPLY_POLL_SEC)

        deadline = loop.time() + timeout_ms / 1000
        while True:
            self.ensure_running()
            generating = await self._generating()
            copy = await copy_there()
            if not generating and copy:
                return
            if loop.time() > deadline:
                missing = " and ".join(
                    m for m, bad in (("the Stop button is still shown", generating),
                                     ("its Copy button is not there", not copy)) if bad)
                raise RuntimeError(f"{what} not finished after "
                                   f"{timeout_ms / 1000:.0f}s: {missing}.")
            await asyncio.sleep(self.REPLY_POLL_SEC)

    # ------------------------------------------------------------------
    # The reply = the first reply after YOUR last message (never a position)
    # ------------------------------------------------------------------
    # Set per session: one element per message you sent / per reply. A session that
    # sets both uses mark_old_prompts (right before sending) and
    # wait_reply_after_prompt: the chat is scrolled to the bottom, the last message
    # of yours is found, and the reply is the first reply after it in page order -
    # so turns the site redraws, drops while out of view, or loads in above can
    # never make an older reply count.
    USER_MSG_SELECTOR: str | None = None
    REPLY_MSG_SELECTOR: str | None = None
    ANCHOR_MATCH_CHARS = 80              # prompt characters compared with your message
    OLD_PROMPT_ATTR = "data-py-old-prompt"
    ANCHOR_ATTR = "data-py-reply"
    ANCHOR_COPY_ATTR = "data-py-reply-copy"

    # (args) -> dict. Both modes first scroll the chat's scroll box to the bottom.
    # mode "mark": marks every message of yours in the page as old -> {count}.
    # mode "find": the last message of yours must be new (not marked old) and hold
    # this prompt (its first ANCHOR_MATCH_CHARS non-space characters, markdown signs
    # ignored) or come with more messages than before the send; the reply is the
    # first reply element after it; its Copy button is the first copy match inside
    # the reply or after it. Both are marked with `tag` -> {state, copy}.
    ANCHOR_REPLY_JS = r"""
        (a) => {
        const all = document.querySelectorAll(a.user + ', ' + a.reply);
        const lastEl = all[all.length - 1];
        for (let el = lastEl && lastEl.parentElement; el && el !== document.body;
             el = el.parentElement) {
            const s = getComputedStyle(el);
            if (/(auto|scroll)/.test(s.overflowY) && el.scrollHeight > el.clientHeight) {
                el.scrollTop = el.scrollHeight;
                break;
            }
        }
        const users = [...document.querySelectorAll(a.user)];
        if (a.mode === 'mark') {
            users.forEach(u => u.setAttribute(a.old, '1'));
            return {count: users.length};
        }
        for (const attr of [a.mark, a.markCopy])
            document.querySelectorAll('[' + attr + '="' + a.tag + '"]')
                .forEach(e => e.removeAttribute(attr));
        const last = users[users.length - 1];
        if (!last) return {state: 'no message of yours in the page'};
        const squash = s => (s || '').replace(/[\s*_`#>|~-]+/g, '');
        const want = squash(a.prompt).slice(0, a.n);
        // "includes", not "startsWith": Gemini puts a hidden "You said <first line…>"
        // label before the prompt text inside user-query.
        const shown = !!want && squash(last.innerText).includes(want);
        if (last.hasAttribute(a.old) || !(shown || users.length > a.before))
            return {state: 'your message is not shown yet'};
        const follows = (x, y) =>
            !!(x.compareDocumentPosition(y) & Node.DOCUMENT_POSITION_FOLLOWING) && !x.contains(y);
        const r = [...document.querySelectorAll(a.reply)]
            .find(el => follows(last, el) && !el.contains(last));
        if (!r) return {state: 'no reply after your message yet'};
        r.setAttribute(a.mark, a.tag);
        const c = [...document.querySelectorAll(a.copy)]
            .find(el => r.contains(el) || follows(r, el));
        if (c) c.setAttribute(a.markCopy, a.tag);
        return {state: 'ok', copy: !!c};
        }
        """

    async def _anchor_js(self, **args) -> dict:
        """
        Inputs: args - mode ("mark" / "find") and, for "find", copy, prompt, before,
        tag; the selectors and attribute names are filled in here.
        Output: dict - what ANCHOR_REPLY_JS returned; {"state": "page unreadable
        (...)"} when the page cannot be read. Never raises.
        """
        args.update(user=self.USER_MSG_SELECTOR, reply=self.REPLY_MSG_SELECTOR,
                    n=self.ANCHOR_MATCH_CHARS, old=self.OLD_PROMPT_ATTR,
                    mark=self.ANCHOR_ATTR, markCopy=self.ANCHOR_COPY_ATTR)
        args.setdefault("copy", "button")
        args.setdefault("prompt", "")
        args.setdefault("before", 0)
        args.setdefault("tag", "")
        try:
            return await self.page.evaluate(self.ANCHOR_REPLY_JS, args) or {}
        except Exception as e:
            return {"state": f"page unreadable ({type(e).__name__})"}

    async def mark_old_prompts(self) -> int:
        """
        Inputs: none.
        Output: int - messages of yours now in the page (USER_MSG_SELECTOR), after
        scrolling the chat to the bottom and marking each of them as old
        (OLD_PROMPT_ATTR), so none of them can be taken for the prompt about to be
        sent. Call right before sending. 0 when the session sets no
        USER_MSG_SELECTOR / REPLY_MSG_SELECTOR or the page cannot be read.
        Never raises.
        """
        if not (self.USER_MSG_SELECTOR and self.REPLY_MSG_SELECTOR):
            return 0
        return int((await self._anchor_js(mode="mark")).get("count") or 0)

    async def refresh_reply_marks(self) -> None:
        """
        Inputs: none.
        Output: None. Runs the last wait_reply_after_prompt search once more, so its
        reply / Copy locators point at the current elements again after the site
        redrew them. Never raises.
        """
        look = getattr(self, "_reply_look", None)
        if look is not None:
            try:
                await look()
            except Exception:
                pass

    async def wait_reply_after_prompt(self, prompt_text: str | None, before: int,
                                      copy_selector: str, start_timeout_ms: int,
                                      timeout_ms: int, appear_ms: int = 0,
                                      blocked=None, what: str = "reply"):
        """
        Inputs: prompt_text (str|None) - the prompt just sent; before (int) - what
        mark_old_prompts returned before sending; copy_selector (str) - CSS of a
        reply's own Copy button; start_timeout_ms (int) - most time for the reply to
        appear; timeout_ms (int) - most time for it to finish; appear_ms (int) -
        first give a Stop button this long to show up (cut short once the Copy
        button is there); blocked (async callable|None) - called while no reply is
        there yet, raises to stop (a limit banner); what (str) - name for the log.
        Output: (reply, copy) - Locators of the reply and its Copy button, once, in
        the same check, no Stop button is visible and the Copy button is there. On
        every check (REPLY_POLL_SEC) the chat is scrolled to the bottom and the
        reply is found again as the first reply after your last message
        (ANCHOR_REPLY_JS), so a redraw only delays it. Raises RuntimeError on a
        timeout (with the last state seen), whatever `blocked` raises, or when the
        session stops.
        """
        tag = uuid.uuid4().hex[:12]
        reply = self.page.locator(f'[{self.ANCHOR_ATTR}="{tag}"]').first
        copy = self.page.locator(f'[{self.ANCHOR_COPY_ATTR}="{tag}"]').first

        async def look() -> dict:
            """Inputs: none. Output: dict - one ANCHOR_REPLY_JS search (marks again)."""
            return await self._anchor_js(mode="find", copy=copy_selector,
                                         prompt=prompt_text or "", before=int(before),
                                         tag=tag)

        self._reply_look = look
        loop = asyncio.get_running_loop()
        deadline = loop.time() + start_timeout_ms / 1000
        res = await look()
        while res.get("state") != "ok":
            self.ensure_running()
            if blocked is not None:
                await blocked()
            if loop.time() > deadline:
                raise RuntimeError(f"no {what} appeared within "
                                   f"{start_timeout_ms / 1000:.0f}s ({res.get('state')}).")
            await asyncio.sleep(self.REPLY_POLL_SEC)
            res = await look()
        print(f"[{self._tag()}] {what} found: the first reply after your last message.")

        appear_end = loop.time() + appear_ms / 1000
        while (loop.time() < appear_end and not res.get("copy")
               and not await self._generating()):
            self.ensure_running()
            await asyncio.sleep(self.REPLY_POLL_SEC)
            res = await look()

        deadline = loop.time() + timeout_ms / 1000
        while True:
            self.ensure_running()
            res = await look()
            generating = await self._generating()
            if res.get("state") == "ok" and res.get("copy") and not generating:
                return reply, copy
            if loop.time() > deadline:
                missing = " and ".join(
                    m for m, bad in (("the Stop button is still shown", generating),
                                     ("its Copy button is not there", not res.get("copy")),
                                     (f"the reply is gone ({res.get('state')})",
                                      res.get("state") != "ok")) if bad)
                raise RuntimeError(f"{what} not finished after "
                                   f"{timeout_ms / 1000:.0f}s: {missing}.")
            await asyncio.sleep(self.REPLY_POLL_SEC)

    @staticmethod
    def same_as_prompt(reply: str, prompt: str | None) -> bool:
        """
        Inputs: reply (str) - text read as the reply; prompt (str | None) - the prompt
        just sent.
        Output: bool - True when they are the same text (whitespace ignored): the Copy
        button that was clicked belongs to the prompt, not to the reply.
        """
        if not prompt:
            return False
        return " ".join(reply.split()) == " ".join(prompt.split())

    ERROR_MAX_CHARS = 8000   # longer error texts keep only their tail in meta.json

    @staticmethod
    def describe_error(exc: BaseException) -> str:
        """
        Inputs: exc (BaseException) - what stopped a pipeline.
        Output: str - "cancelled (stopped by the user)" for a cancel, else the
        formatted traceback (ending in "Type: message").
        """
        if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt)):
            return "cancelled (stopped by the user)"
        return "".join(traceback.format_exception(exc)).strip()

    @property
    def run_finished(self) -> bool:
        """Inputs: none. Output: bool - run_status holds a final result ("success"/"fail")."""
        return self.run_status.get("status") in ("success", "fail")

    def _clip_error(self, error: str) -> str:
        """
        Inputs: error (str) - a failure reason or traceback.
        Output: str - stripped; when longer than ERROR_MAX_CHARS only its tail
        is kept, marked "...(truncated)...".
        """
        msg = str(error).strip()
        if len(msg) > self.ERROR_MAX_CHARS:
            msg = "...(truncated)...\n" + msg[-self.ERROR_MAX_CHARS:]
        return msg

    def record_run_progress(self, pipeline: str, phase: str, **fields) -> None:
        """
        Inputs: pipeline (str) - e.g. "python"; phase (str) - what the run is
        doing now ("starting the chat", "check 2: running", ...); fields -
        JSON-serializable progress fields (folder, attempt, checklist,
        last_check, last_error, ...), merged over the earlier ones.
        Output: None. Sets run_status to {"pipeline", "status": "running",
        "started_at", "updated_at", "phase", **fields} and rewrites
        <session>/session_meta.json, so a run that is killed before it records a
        result still shows how far it got. "last_error" is clipped like
        "error". Never raises (write errors are printed).
        """
        now = datetime.now().isoformat(timespec="seconds")
        running = self.run_status.get("status") == "running"
        status = dict(self.run_status) if running else {"started_at": now}
        if fields.get("last_error"):
            fields["last_error"] = self._clip_error(fields["last_error"])
        status.update(fields)
        status.update(pipeline=pipeline, status="running", phase=phase, updated_at=now)
        self.run_status = status
        self._write_session_meta()

    def record_run_result(self, pipeline: str, ok: bool,
                          error: str | None = None, **extra) -> None:
        """
        Inputs: pipeline (str) - e.g. "python", "csharp", "sync"; ok (bool);
        error (str|None) - why it failed (ignored on success); extra -
        JSON-serializable fields to store too (folder, sync_result, ...).
        Output: None. Sets run_status to {"pipeline", "status": "success"|"fail",
        "finished_at", ["error"], **extra} and rewrites <session>/session_meta.json.
        When a run is in progress, the fields record_run_progress() wrote
        (started_at, phase, attempt, last_check, ...) are kept; on success
        "last_error" is dropped. Never raises.
        """
        running = self.run_status.get("status") == "running"
        status = dict(self.run_status) if running else {}
        status.pop("updated_at", None)
        status.update(pipeline=pipeline, status="success" if ok else "fail",
                      finished_at=datetime.now().isoformat(timespec="seconds"))
        if ok:
            status.pop("last_error", None)
        else:
            status["error"] = self._clip_error(error or "") or "unknown error"
        status.update(extra)
        self.run_status = status
        self._write_session_meta()

        line = f"[Log] {pipeline}: {status['status']}"
        if not ok:
            line += f" - {self.error_summary(status['error'])}"
        print(line)
        self._schedule_result_overlay()

    @staticmethod
    def error_summary(error: str) -> str:
        """
        Inputs: error (str) - a recorded failure reason or traceback.
        Output: str - its most telling line: the last one of a traceback
        ("Type: message"), else the first one (the reason's summary).
        """
        lines = (error or "").strip().splitlines() or ["unknown error"]
        tail = lines[0].startswith(("Traceback", "...(truncated)..."))
        return lines[-1] if tail else lines[0]

    def _schedule_result_overlay(self) -> None:
        """
        Inputs: none.
        Output: None. Runs show_run_result_overlay() on the running event loop
        (record_run_result is sync, but every pipeline calls it from async
        code, on success, failure and Stop alike); does nothing when no loop
        is running. The task is kept in self._overlay_task so it is not
        garbage-collected before it runs.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._overlay_task = loop.create_task(self.show_run_result_overlay())

    async def show_run_result_overlay(self) -> None:
        """
        Inputs: none.
        Output: None. Replaces the status overlay (e.g. "Querying LLM...") with
        the last result in run_status: green "Done: <pipeline> succeeded" or
        red "Stopped: <pipeline> failed - <reason>" (reason cut to 200
        characters). Nothing when no result is recorded. Page errors are
        ignored (see update_overlay).
        """
        st = self.run_status
        if not st:
            return
        name = st.get("pipeline", "run")
        if st.get("status") == "success":
            await self.update_overlay(f"Done: {name} succeeded", color=self.OVERLAY_OK)
            return
        reason = self.error_summary(st.get("error", ""))
        if len(reason) > 200:
            reason = reason[:197] + "..."
        await self.update_overlay(f"Stopped: {name} failed - {reason}",
                                  color=self.OVERLAY_FAIL)

    # ------------------------------------------------------------------
    # Agents (lazy, composition)
    # ------------------------------------------------------------------

    @property
    def coding_agent(self) -> PythonAgent:
        """Inputs: none. Output: PythonAgent - created on first use, bound to this bot."""
        if self._coding_agent is None:
            self._coding_agent = PythonAgent(self)
        return self._coding_agent

    @property
    def latex_agent(self) -> LatexAgent:
        """Inputs: none. Output: LatexAgent - created on first use, bound to this bot."""
        if self._latex_agent is None:
            self._latex_agent = LatexAgent(self)
        return self._latex_agent

    def _make_agent(self, kind: str):
        """
        Inputs: kind (str) - "python"|"cpp"|"csharp"|"java"|"javascript"|"web"|
        "go"|"lean"|"latex"|"markdown"|"text".
        Output: the agent object for it (bound to this bot). Raises ValueError
        for an unknown kind. Non-Python agents are imported lazily (docker,
        Playwright, ...).
        """
        if kind == "python":
            return self.coding_agent
        if kind == "latex":
            return self.latex_agent
        if kind == "cpp":
            from agents.cpp_agent import CppAgent
            return CppAgent(self)
        if kind == "csharp":
            from agents.csharp_agent import CSharpAgent
            return CSharpAgent(self)
        if kind == "lean":
            from agents.lean_agent import LeanAgent
            return LeanAgent(self)
        if kind == "java":
            from agents.java_agent import JavaAgent
            return JavaAgent(self)
        if kind == "javascript":
            from agents.js_agent import JsAgent
            return JsAgent(self)
        if kind == "web":
            from agents.web_agent import WebAgent
            return WebAgent(self)
        if kind == "go":
            from agents.go_agent import GoAgent
            return GoAgent(self)
        if kind == "markdown":
            from agents.md_agent import MarkdownAgent
            return MarkdownAgent(self)
        if kind == "text":
            from agents.txt_agent import TextAgent
            return TextAgent(self)
        if kind == "multi":
            from agents.multi_agent import MultiAgent
            return MultiAgent(self)
        raise ValueError(f"unknown agent kind: {kind!r}")

    async def run(
        self,
        task: str,
        target_filename: str | Path | None = None,
        folder_name: str | Path | None = None,
        include: Iterable[str] | None = None,
        exclude: Iterable[str] | None = None,
        files: Iterable[str] | None = None,
        test_files: Iterable[str] | None = None,
        **kwargs,
    ) -> bool:
        """
        Inputs: task (str); target_filename (str|Path|None) - older name of ONE test
        file (relative to folder_name, or a full path; kept for old callers: it is added
        to test_files and no longer pasted into the prompt); folder_name
        (str|Path|None) - project folder (also the chat-title suffix);
        test_files (Iterable[str]|None) - the Test files: programs of the project that
        every check runs after the LLM's own tests, each must exit with code 0 (names /
        globs at any depth or paths with "/", relative to folder_name; local/
        ignore_rules.py syntax; MultiAgent.run); None/empty = none listed (each language
        then runs the program it finds by itself);
        include (Iterable[str]|None) - the Include list (local/ignore_rules.py
        syntax, gitignore style, e.g. "src/", "*.py"): the only files the LLM sees
        in the folder tree, the pasted project files and extra-file requests
        (input files are always sent); None/empty = all; exclude
        (Iterable[str]|None) - the Ignore list
        (local/ignore_rules.py syntax: names / globs at any depth, paths with
        "/" relative to the working folder): those files are never listed,
        scanned, checkpointed or sent when the LLM asks for them; None = the
        agents' SKIP_DIRS; files (Iterable[str]|None) - the
        run's input files, relative to folder_name, any type: every prompt holds
        them in full. Stored on the
        bot as context_include / context_exclude / context_files for this run;
        kwargs - forwarded to MultiAgent.run (max_rounds, extra_prompt, include_source,
        include_cascade, timeout, del_chat_after_finish, resume_url,
        acceptance_tests, ...); ones it does not know (an old agent= or
        output_folder=) are ignored.
        Output: bool - MultiAgent's result. No agent is chosen at the start: MultiAgent
        (agents/multi_agent.py) runs the task and hands every file to the agent of its
        type - its edits and its check - so a run may mix languages and documents.
        Side effect: the session's first run places its log folder in the chat title's
        folder, log/<chat title>/<time>_<task>/ (_name_session_dir; a run without a
        title gets default_chat_title first), before anything is written to it.
        meta.json gets "status": "running" (with "phase") as soon
        as the run starts, updated as it goes, then "success" /
        "fail" and, on failure, "error" (recorded here when MultiAgent did not
        record it, e.g. an error before its loop started).
        """
        self.run_status = {}
        self.task_checklist = None
        if not self.chat_title:                # the title PipelineAgent would give it
            self.chat_title = self.default_chat_title(folder_name)
        self._name_session_dir(task)
        self.context_include = list(include) if include else None
        self.context_exclude = None if exclude is None else list(exclude)
        self.context_files = [str(f) for f in files or []]
        try:
            self.record_run_progress(
                "multi", "starting",
                folder=str(folder_name) if folder_name else None,
                target=str(target_filename) if target_filename else None,
                task=task,
            )
            ag = self._make_agent("multi")
            ok = await ag.run(
                task=task, target_filename=target_filename,
                folder_name=folder_name, test_files=test_files, **kwargs,
            )
        except BaseException as e:
            if not self.run_finished:            # MultiAgent did not record it
                self.record_run_result("multi", False, self.describe_error(e))
            raise

        if not self.run_finished:
            self.record_run_result(
                "multi", bool(ok), None if ok else "The pipeline returned False."
            )
        return ok

    # ------------------------------------------------------------------
    # Browser start-up (used by _initialize_provider)
    # ------------------------------------------------------------------
    # Two ways a session opens its browser (open_browser):
    #   - login on  -> start_chrome(): runs the real google-chrome with the session's
    #                  persistent profile (self.profile_dir) and attaches over CDP
    #                  (self.debug_port). Headless uses "--headless=new" (the full
    #                  Chrome engine, same profile/cookies as the window).
    #   - login off -> launch_browser(): a fresh Playwright Chromium.
    # Both honour self.headless. Headless Chrome reports "HeadlessChrome" in its user
    # agent, which several of these sites block, so headless runs send the normal
    # Chrome user agent.

    CHROME_BINARY = "google-chrome"
    # The Chrome setup.ps1 found (Windows has no google-chrome on PATH); setup.sh puts a
    # google-chrome shim in .venv/bin instead, which run.sh puts first on PATH.
    CHROME_PATH_FILE = Path(__file__).resolve().parents[2] / ".venv" / "chrome-path.txt"
    HEADLESS_WINDOW_SIZE = "1280,900"
    CHROME_CONNECT_TRIES = 30     # x 0.5 s = 15 s for Chrome to open its debug port
    CHROME_CLOSE_WAIT_SEC = 10    # wait for an earlier Chrome to exit after closing it

    @staticmethod
    def chrome_major_version(binary: str = "google-chrome") -> str | None:
        """
        Inputs: binary (str) - Chrome executable.
        Output: str | None - major version ("131") from `<binary> --version`, or None
        when Chrome cannot be run or the output has no version.
        """
        try:
            out = subprocess.run([binary, "--version"], capture_output=True,
                                 text=True, timeout=10).stdout
        except Exception:
            return None
        match = re.search(r"(\d+)\.\d+", out or "")
        return match.group(1) if match else None

    @staticmethod
    def normal_user_agent(version: str | None) -> str | None:
        """
        Inputs: version (str | None) - Chrome version ("131.0.6778.85" or just "131").
        Output: str | None - the user agent a normal (windowed) Chrome of that major
        version sends on this OS, without "Headless"; None when version is unknown.
        """
        major = str(version or "").split(".")[0]
        if not major.isdigit():
            return None
        if sys.platform == "darwin":
            system = "Macintosh; Intel Mac OS X 10_15_7"
        elif sys.platform.startswith("win"):
            system = "Windows NT 10.0; Win64; x64"
        else:
            system = "X11; Linux x86_64"
        return (f"Mozilla/5.0 ({system}) AppleWebKit/537.36 "
                f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36")

    @classmethod
    def chrome_binary(cls) -> str:
        """
        Inputs: none.
        Output: str - the Chrome to start: CHROME_BINARY when it is on PATH (Linux: the
        real google-chrome or setup.sh's shim), else the path setup.ps1 saved in
        CHROME_PATH_FILE (Windows), else CHROME_BINARY (starting it then fails with
        "not found").
        """
        if shutil.which(cls.CHROME_BINARY):
            return cls.CHROME_BINARY
        try:
            saved = cls.CHROME_PATH_FILE.read_text(encoding="utf-8-sig").strip()
        except OSError:
            saved = ""
        return saved if saved and Path(saved).is_file() else cls.CHROME_BINARY

    def chrome_command(self, extra_args=()) -> list[str]:
        """
        Inputs: extra_args (iterable[str]) - more Chrome switches. Uses
        self.profile_dir, self.debug_port, self.headless and chrome_binary().
        Output: list[str] - the Chrome command line. Headless adds --headless=new, a
        window size (pages lay out as on a desktop) and the normal user agent.
        """
        args = [
            self.chrome_binary(),
            f"--user-data-dir={self.profile_dir}",
            "--remote-debugging-address=127.0.0.1",
            f"--remote-debugging-port={self.debug_port}",
            "--no-first-run",
            "--no-default-browser-check",
            *extra_args,
        ]
        if self.headless:
            args += ["--headless=new", f"--window-size={self.HEADLESS_WINDOW_SIZE}"]
            agent = self.normal_user_agent(self.chrome_major_version(self.chrome_binary()))
            if agent:
                args.append(f"--user-agent={agent}")
        return args

    @staticmethod
    def port_in_use(port: int) -> bool:
        """
        Inputs: port (int).
        Output: bool - True if something listens on 127.0.0.1:port.
        """
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.5)
            return sock.connect_ex(("127.0.0.1", port)) == 0

    @staticmethod
    def profile_owner_pid(profile_dir: str | Path) -> int | None:
        """
        Inputs: profile_dir (str|Path) - Chrome user-data dir.
        Output: int | None - pid of the running Chrome that holds this profile (its
        SingletonLock link, "<host>-<pid>"), or None when the profile is free, the
        lock is stale, or the OS has no such lock (Windows).
        """
        lock = Path(profile_dir) / "SingletonLock"
        try:
            target = os.readlink(lock)
        except OSError:
            return None
        match = re.search(r"-(\d+)$", target)
        if not match:
            return None
        pid = int(match.group(1))
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return None
        except PermissionError:
            return pid
        return pid

    async def _connect_cdp(self, tries: int, process=None):
        """
        Inputs: tries (int) - attempts 0.5 s apart; process (Popen | None) - the
        Chrome just started (stop early if it exits). Uses self.debug_port.
        Output: Browser | None - connected over CDP, or None if it never answered.
        """
        for _ in range(tries):
            try:
                return await self.playwright.chromium.connect_over_cdp(
                    f"http://127.0.0.1:{self.debug_port}")
            except Exception:
                if process is not None and process.poll() is not None:
                    return None
                await asyncio.sleep(0.5)
        return None

    async def _close_running_chrome(self, browser) -> None:
        """
        Inputs: browser (Browser) - connected over CDP to an earlier Chrome.
        Output: None. Asks that Chrome to quit (CDP Browser.close) and waits up to
        CHROME_CLOSE_WAIT_SEC for self.debug_port and self.profile_dir to be free.
        """
        try:
            cdp = await browser.new_browser_cdp_session()
            await cdp.send("Browser.close")
        except Exception:
            pass
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.CHROME_CLOSE_WAIT_SEC
        while loop.time() < deadline:
            if (not self.port_in_use(self.debug_port)
                    and self.profile_owner_pid(self.profile_dir) is None):
                return
            await asyncio.sleep(0.25)

    # ------------------------------------------------------------------
    # One Chrome shared by several sessions (same debug port, same process)
    # ------------------------------------------------------------------
    # Sessions of the same LLM use the same profile and debug port, so they share one
    # Chrome: the first one starts it (or finds it open), the others attach to it, and
    # each works in its OWN tab. _CHROME_SHARE keeps, per port, the sessions using it
    # and the Chrome process that was started for it, so the last session to stop is
    # the one that closes it - a session that stops while others still work only closes
    # its own tab. Only sessions of this process are known (e.g. the GUI's runs).
    _CHROME_SHARE: dict = {}
    _CHROME_SHARE_LOCK = threading.Lock()
    _CHROME_PORT_LOCKS: dict = {}

    @classmethod
    def _chrome_port_lock(cls, port: int) -> threading.Lock:
        """
        Inputs: port (int) - a Chrome debug port.
        Output: threading.Lock - the lock that lets only one session at a time start /
        attach to the Chrome on that port (two sessions starting it at once would both
        launch Chrome on the same profile, and the second would fail).
        """
        with cls._CHROME_SHARE_LOCK:
            return cls._CHROME_PORT_LOCKS.setdefault(port, threading.Lock())

    def _register_chrome(self) -> bool:
        """
        Inputs: none (uses self.debug_port and self.chrome_process).
        Output: bool - True when this is the only session of this process now using the
        Chrome on that port (it may then take over a tab already open there). Records the
        session, and the Chrome process when this session started it.
        """
        with self._CHROME_SHARE_LOCK:
            entry = self._CHROME_SHARE.setdefault(self.debug_port,
                                                  {"users": set(), "process": None})
            first = not entry["users"]
            entry["users"].add(id(self))
            if self.chrome_process is not None:
                entry["process"] = self.chrome_process
        self._chrome_port = self.debug_port
        return first

    def chrome_in_use_by_others(self) -> bool:
        """
        Inputs: none.
        Output: bool - True when another session of this process still uses the same
        Chrome (so this one must not close or kill it). Never raises.
        """
        port = getattr(self, "_chrome_port", None)
        if port is None:
            return False
        with self._CHROME_SHARE_LOCK:
            users = self._CHROME_SHARE.get(port, {}).get("users", set())
            return bool(users - {id(self)})

    def _release_chrome(self) -> bool:
        """
        Inputs: none.
        Output: bool - True when the Chrome is still used by another session (shared):
        then self.chrome_process is set to None, so this session's stop() never kills it.
        False when this was the last user (or the session never used a shared Chrome):
        self.chrome_process becomes the process that was started for it, if any, so the
        session's stop() closes it as before. Safe to call more than once.
        """
        port = getattr(self, "_chrome_port", None)
        if port is None:
            return False
        self._chrome_port = None
        with self._CHROME_SHARE_LOCK:
            entry = self._CHROME_SHARE.get(port)
            if entry is None:
                return False
            entry["users"].discard(id(self))
            if entry["users"]:
                self.chrome_process = None
                return True
            self._CHROME_SHARE.pop(port, None)
            self.chrome_process = self.chrome_process or entry["process"]
            return False

    @staticmethod
    async def _is_headless(browser) -> bool | None:
        """
        Inputs: browser (Browser) - connected over CDP.
        Output: bool | None - True for a headless Chrome (its product is
        "HeadlessChrome/..."), False for a windowed one, None when it cannot be told.
        """
        try:
            cdp = await browser.new_browser_cdp_session()
            version = await cdp.send("Browser.getVersion")
            return "headless" in str(version.get("product", "")).lower()
        except Exception:
            return None

    def _seed_profile(self, tag: str) -> None:
        """
        Inputs: tag (str) - log prefix ("Claude").
        Output: None. Makes this session's default profile folder
        (~/.config/<PROFILE_DIR_NAME>, no profile_dir given) inherit everything of the
        template profile ~/.config/<TEMPLATE_PROFILE_DIR_NAME> - cookies and sign-ins,
        site storage, history, bookmarks, saved passwords, extensions, settings - by
        copying it there once, without PROFILE_SEED_SKIP (lock files, caches). A
        folder that is not marked as such a copy yet (SEED_MARK: never copied, made
        empty by Chrome, or copied before the mark existed) is moved aside to
        "<name>.before-seed-<time>" (kept, nothing deleted) and copied anew. The copy
        goes to "<name>.seeding" first and is renamed when complete, so a half-made
        copy is never used. Every outcome is printed. Raises RuntimeError when a
        running Chrome holds the template or this folder (a copy of an open profile
        can be broken): close it once and start again. A copy that fails otherwise is
        printed and removed, and Chrome starts with whatever folder is there.
        """
        target = Path(self.profile_dir)
        template = Path.home() / ".config" / self.TEMPLATE_PROFILE_DIR_NAME
        if not self._seed_from_template:
            print(f"[{tag}] Profile {target} was given by the caller; not copied from "
                  "the template.")
            return
        if target.resolve() == template.resolve():
            return                             # this session uses the template itself
        if (target / self.SEED_MARK).exists():
            return                             # already inherited the template
        if not template.is_dir():
            print(f"[{tag}] No template profile {template}; using {target} as it is.")
            return
        for folder in (template, target):
            owner = self.profile_owner_pid(folder) if folder.exists() else None
            if owner is not None:
                raise RuntimeError(
                    f"The {tag} profile {target} is made once as a copy of {template}, "
                    f"but a Chrome (pid {owner}) has {folder} open. Close it (e.g. "
                    f"cadence --stop) and start the {tag} run again; this is "
                    "needed only this once.")
        if target.exists():
            old = target.with_name(f"{target.name}.before-seed-"
                                   f"{datetime.now():%Y%m%d_%H%M%S}")
            target.rename(old)
            print(f"[{tag}] {target} was not a copy of the template; moved it to {old}.")
        tmp = target.with_name(target.name + ".seeding")
        shutil.rmtree(tmp, ignore_errors=True)
        print(f"[{tag}] Copying the profile {template} to {target} (cookies, sign-ins "
              "and settings included; caches left out)...")
        try:
            shutil.copytree(template, tmp, symlinks=True,
                            ignore=shutil.ignore_patterns(*self.PROFILE_SEED_SKIP))
            (tmp / self.SEED_MARK).write_text(
                f"{template}\n{datetime.now().isoformat(timespec='seconds')}\n",
                encoding="utf-8")
            tmp.rename(target)
            print(f"[{tag}] Profile ready: {target}")
        except OSError as e:
            shutil.rmtree(tmp, ignore_errors=True)
            print(f"[{tag}] Could not copy the profile ({e}); Chrome starts with "
                  f"{target} as it is - sign in once in its window.")

    async def start_chrome(self, tag: str, extra_args=()):
        """
        Inputs: tag (str) - log prefix ("Gemini"); extra_args (iterable[str]) - more
        Chrome switches. Uses self.playwright (started), self.profile_dir,
        self.debug_port and self.headless.
        Output: (Popen | None, Browser) - the Chrome process this call started (None
        when an already open windowed Chrome was reused) and the CDP-connected
        browser. A Chrome already on debug_port is reused when windowed; when
        headless it is closed first, since an open window cannot become headless.
        Raises RuntimeError if the profile is held by a Chrome on another port, or
        Chrome cannot be started / reached.
        """
        self._seed_profile(tag)            # first start: a copy of the template profile
        profile_dir = Path(self.profile_dir)
        profile_dir.mkdir(parents=True, exist_ok=True)
        port = self.debug_port

        if self.port_in_use(port):
            running = await self._connect_cdp(tries=4)
            if running is not None:
                is_headless = await self._is_headless(running)
                # In use = another session of this process works in it, OR it still has a
                # tab on the site (a session of another process - a second GUI, a script -
                # or you). Such a Chrome is never closed: closing it would kill that work.
                others = (bool(self._CHROME_SHARE.get(port, {}).get("users"))
                          or self._site_tabs(running) > 0)
                if is_headless is None or is_headless == bool(self.headless) or others:
                    # Same kind (or in use): attach to it; this session gets its own tab.
                    if is_headless is not None and is_headless != bool(self.headless):
                        kind = "headless" if is_headless else "windowed"
                        print(f"[{tag}] The Chrome on port {port} is {kind} and is in use "
                              f"(a {self.HOST} tab is open); using it as it is instead of "
                              "closing it.")
                    else:
                        print(f"[{tag}] Reusing the Chrome already open on port {port}.")
                    return None, running
                print(f"[{tag}] A {'headless' if is_headless else 'windowed'} Chrome with no "
                      f"{self.HOST} tab is open on port {port}; closing it so this run can "
                      f"start {'headless' if self.headless else 'windowed'}.")
                await self._close_running_chrome(running)
            if self.port_in_use(port):
                raise RuntimeError(
                    f"Port {port} is taken by something that is not a usable Chrome. "
                    f"Close it or give the {tag} session another debug_port.")

        owner = self.profile_owner_pid(profile_dir)
        if owner is not None:
            raise RuntimeError(
                f"The Chrome profile {profile_dir} is already open in another Chrome "
                f"(pid {owner}) that is not on port {port}, e.g. another session "
                f"using the same profile. Close that Chrome, or give the {tag} "
                "session its own profile_dir.")

        process = subprocess.Popen(self.chrome_command(extra_args))
        print(f"[{tag}] Starting Chrome with persistent profile"
              f"{' (headless)' if self.headless else ''}...")

        browser = await self._connect_cdp(self.CHROME_CONNECT_TRIES, process)
        if browser is None:
            code = process.poll()
            try:
                process.terminate()
            except Exception:
                pass
            raise RuntimeError(
                f"Could not connect to Chrome on 127.0.0.1:{port}"
                + (f" (Chrome exited with code {code})" if code is not None else ""))
        return process, browser

    async def launch_browser(self):
        """
        Inputs: none (uses self.playwright and self.headless).
        Output: (Browser, BrowserContext) - a fresh Playwright Chromium (no saved
        login) and a new context in it; headless contexts send the normal user agent.
        """
        browser = await self.playwright.chromium.launch(
            headless=self.headless, args=list(self.CHROME_EXTRA_ARGS))
        options = {}
        if self.headless:
            agent = self.normal_user_agent(browser.version)
            if agent:
                options["user_agent"] = agent
        context = await browser.new_context(**options)
        return browser, context

    @staticmethod
    def pick_page(context, host: str):
        """
        Inputs: context (BrowserContext); host (str) - e.g. "gemini.google.com" (kept for
        callers; a tab on it is never taken).
        Output: Page | None - a blank tab to work in (about:blank or Chrome's new-tab
        page, e.g. the start tab of a Chrome just launched), else None (open a new tab).
        A tab already on the site is never taken over: it may belong to another session
        - of this process or another one - which would then lose its chat.
        """
        for page in context.pages:
            url = page.url or ""
            if url in ("", "about:blank") or url.startswith(("chrome://newtab",
                                                             "chrome://new-tab-page")):
                return page
        return None

    def _site_tabs(self, browser=None, exclude=None) -> int:
        """
        Inputs: browser (Browser|None) - a CDP-connected Chrome (None = self.browser);
        exclude (Page|None) - a tab not to count (this session's own).
        Output: int - open tabs on this session's site (HOST) in that Chrome, in every
        context: tabs of other sessions (any process) or opened by hand. 0 when it
        cannot be read. Never raises.
        """
        try:
            browser = browser or self.browser
            return sum(1 for ctx in browser.contexts for page in ctx.pages
                       if page is not exclude and self.HOST and self.HOST in (page.url or ""))
        except Exception:
            return 0

    @staticmethod
    async def _focus_page(context, page):
        """
        Inputs: context (BrowserContext); page (Page).
        Output: CDPSession | None - the CDP session that turned on focus emulation for
        the page (it must stay attached: Chrome drops the emulation when it detaches),
        None when it failed. Makes the page act as focused, so the clipboard API and
        focus-dependent UI work without a visible window. Never raises.
        """
        try:
            cdp = await context.new_cdp_session(page)
            await cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
            return cdp
        except Exception:
            return None

    async def emulate_focus(self, context) -> None:
        """
        Inputs: context (BrowserContext) - a CDP-connected Chrome context.
        Output: None. Turns on focus emulation for THIS session's own tab (self.page)
        only, and keeps its CDP session in self._focus_cdp (Playwright does this itself
        only for browsers it launched). Other sessions' tabs are left alone: Chrome
        keeps one on/off focus-emulation switch per tab, so when one session's
        connection closed (its run ended or failed) it switched the emulation off in
        every tab it had turned it on in - the other sessions' pages then lost their
        focus as soon as another window was opened or activated. ensure_focus turns it
        on again if it is lost anyway.
        """
        if self.page is not None:
            self._focus_cdp = await self._focus_page(context, self.page)

    # ensure_focus: most often the page's focus is checked (keep_visible / wait loops).
    FOCUS_CHECK_SEC = 3

    async def ensure_focus(self, force: bool = False) -> bool:
        """
        Inputs: force (bool) - check now, even if checked less than FOCUS_CHECK_SEC ago.
        Output: bool - True when the page reports document.hasFocus() (now, or after
        focus emulation was turned on again); False when it still does not or cannot be
        read. When the page lost its focus (another window opened or was activated and
        the emulation was dropped), the old CDP session is detached and focus emulation
        is turned on again in a fresh one (_focus_page). Never raises.
        """
        if self.page is None or self.context is None:
            return False
        loop = asyncio.get_running_loop()
        if not force and loop.time() - getattr(self, "_focus_checked", -1e9) < self.FOCUS_CHECK_SEC:
            return True
        self._focus_checked = loop.time()

        async def has_focus() -> bool | None:
            """Inputs: none. Output: bool | None - document.hasFocus(); None if unreadable."""
            try:
                return bool(await asyncio.wait_for(
                    self.page.evaluate("() => document.hasFocus()"), timeout=3))
            except Exception:
                return None

        focused = await has_focus()
        if focused is None:
            return False
        if focused:
            return True
        print(f"[{self._tag()}] The page lost its focus (another window took it); "
              "turning focus emulation on again.")
        old = getattr(self, "_focus_cdp", None)
        self._focus_cdp = None
        if old is not None:
            try:
                await old.detach()
            except Exception:
                pass
        self._focus_cdp = await self._focus_page(self.context, self.page)
        focused = bool(await has_focus())
        if not focused:
            print(f"[{self._tag()}] The page still reports no focus "
                  f"({await self.clipboard_debug()}).")
        return focused

    # The bot's Chrome window stays out of the way WITHOUT being minimized: a minimized
    # window (or a tab that is not the active one of its window) is "hidden" - Chrome
    # draws no frames for it, whatever CHROME_EXTRA_ARGS say, so requestAnimationFrame,
    # IntersectionObserver and ResizeObserver stop. ChatGPT and claude.ai render the
    # streamed reply, its Copy button and their virtualized turn list through those,
    # so a send / reply wait hung until the window was shown again. Instead the window
    # is left in the normal state and parked off-screen (PARK_WINDOW_BOUNDS); with
    # --disable-backgrounding-occluded-windows a covered or off-screen window keeps
    # drawing. keep_visible re-parks it if it gets minimized anyway. While the run waits
    # for you to sign in it is put back where it was (show_window), and parked again
    # afterwards. False = the window behaves as before (opened in front, the tab
    # brought to the front before each prompt). Set per class or per bot.
    BACKGROUND_WINDOW = True
    # Linux / X11: Chrome opens in front as usual, then its window is moved once to the
    # BOTTOM of the window stack (behind every window open now; a normal window, not
    # minimized, not pinned below - it comes in front again when you click it) and the
    # window that was active before Chrome opened gets the focus back. It keeps
    # drawing there. Only when the window manager ignores that request is the window
    # given its "always below" state instead. Needs `wmctrl` and `xprop` (sudo apt
    # install wmctrl x11-utils) and libX11; without them (or on Windows / macOS / a
    # native Wayland Chrome) the window is moved to PARK_WINDOW_BOUNDS instead.
    # False = never lowered.
    LOWER_WINDOW = True
    # Where the parked window goes when it cannot be lowered (CDP
    # Browser.setWindowBounds, screen pixels). Some window managers clamp it back onto
    # the screen. None = do not move it.
    PARK_WINDOW_BOUNDS: dict | None = {"left": -20000, "top": 0, "width": 1280, "height": 900}
    X11_WINDOW_WAIT_SEC = 10       # lower_window: wait this long for Chrome's window to map
    # A window that has just opened is often raised again by the window manager (or
    # Chrome) a moment after it was moved down: lower_window keeps moving it to the
    # bottom for up to this long, until it has stayed there LOWER_STABLE_SEC.
    LOWER_SETTLE_SEC = 6
    LOWER_STABLE_SEC = 1.5
    # Print every step of hide_window / lower_window ("[<LLM>][window] ..."), to find
    # out why the window does not go behind the others. False = only the summary lines.
    WINDOW_DEBUG = True

    def _wdbg(self, msg: str) -> None:
        """
        Inputs: msg (str). Output: None - prints "[<tag>][window] msg" when
        WINDOW_DEBUG is on.
        """
        if self.WINDOW_DEBUG:
            print(f"[{self._tag()}][window] {msg}", flush=True)

    @staticmethod
    def _x11_ok() -> bool:
        """
        Inputs: none.
        Output: bool - True on Linux with an X display and wmctrl installed (what
        lower_window needs).
        """
        return (sys.platform.startswith("linux") and bool(os.environ.get("DISPLAY"))
                and shutil.which("wmctrl") is not None)

    @staticmethod
    def _x11_run(*args: str) -> str:
        """
        Inputs: args (str) - a command and its arguments (wmctrl / xprop).
        Output: str - its stdout ("" on any error or after 3 s). Never raises.
        """
        try:
            return subprocess.run(list(args), capture_output=True, text=True,
                                  timeout=3).stdout or ""
        except Exception:
            return ""

    @classmethod
    def _x11_active_window(cls) -> str | None:
        """
        Inputs: none.
        Output: str | None - the X window id ("0x…") that has the focus now
        (_NET_ACTIVE_WINDOW, read with xprop), None when it cannot be read.
        """
        if not cls._x11_ok() or not shutil.which("xprop"):
            return None
        m = re.search(r"#\s*(0x[0-9a-fA-F]+)",
                      cls._x11_run("xprop", "-root", "_NET_ACTIVE_WINDOW"))
        return m.group(1) if m and int(m.group(1), 16) else None

    def _x11_chrome_windows(self) -> list[str]:
        """
        Inputs: none (uses self.profile_dir / self.chrome_process).
        Output: list[str] - X window ids (wmctrl -l -p) owned by this session's Chrome
        browser process (the pid in the profile's SingletonLock, else the process this
        session started); [] when it is unknown or has no mapped window.
        """
        lock_pid = self.profile_owner_pid(self.profile_dir) if self.login else None
        proc_pid = self.chrome_process.pid if self.chrome_process is not None else None
        pid = lock_pid if lock_pid is not None else proc_pid
        listing = self._x11_run("wmctrl", "-l", "-p")
        wins = []
        for line in listing.splitlines():
            parts = line.split(None, 4)
            if pid is not None and len(parts) >= 3 and parts[2] == str(pid):
                wins.append(parts[0])
        # Logged only when something changed, so the wait loops do not flood the log.
        sig = (lock_pid, proc_pid, tuple(wins), len(listing.splitlines()))
        if sig != getattr(self, "_wdbg_last_wins", None):
            self._wdbg_last_wins = sig
            self._wdbg(f"find windows: profile lock pid={lock_pid}, started process "
                       f"pid={proc_pid} -> looking for pid {pid}; wmctrl lists "
                       f"{len(listing.splitlines())} window(s); matching: {wins or 'none'}")
            if not wins:
                for line in listing.splitlines()[:30]:
                    self._wdbg(f"  wmctrl: {line}")
        return wins

    @staticmethod
    def _x11_restack_bottom(win: str) -> str:
        """
        Inputs: win (str) - an X window id ("0x…").
        Output: str - "sent" when the request was sent, else why not: asks the window manager to put
        the window at the bottom of the stack (EWMH _NET_RESTACK_WINDOW, detail
        Below, no sibling), through libX11 with ctypes (no extra package). Only the
        stacking order changes: the window is not minimized and gets no "below"
        state. Never raises.
        """
        import ctypes
        import ctypes.util
        try:
            name = ctypes.util.find_library("X11")
            if not name:
                return "libX11 not found (ctypes.util.find_library)"
            x = ctypes.cdll.LoadLibrary(name)
            x.XOpenDisplay.restype = ctypes.c_void_p
            x.XOpenDisplay.argtypes = [ctypes.c_char_p]
            x.XDefaultRootWindow.restype = ctypes.c_ulong
            x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
            x.XInternAtom.restype = ctypes.c_ulong
            x.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
            x.XFlush.argtypes = [ctypes.c_void_p]
            x.XCloseDisplay.argtypes = [ctypes.c_void_p]

            class ClientMessage(ctypes.Structure):
                """XClientMessageEvent (format 32)."""
                _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong),
                            ("send_event", ctypes.c_int), ("display", ctypes.c_void_p),
                            ("window", ctypes.c_ulong), ("message_type", ctypes.c_ulong),
                            ("format", ctypes.c_int), ("data", ctypes.c_long * 5)]

            class XEvent(ctypes.Union):
                """XEvent: the client message, padded to the full event size."""
                _fields_ = [("xclient", ClientMessage), ("pad", ctypes.c_long * 24)]

            x.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
                                     ctypes.c_long, ctypes.POINTER(XEvent)]
            dpy = x.XOpenDisplay(None)
            if not dpy:
                return f"XOpenDisplay failed (DISPLAY={os.environ.get('DISPLAY')!r})"
            try:
                ev = XEvent()
                m = ev.xclient
                m.type, m.send_event, m.display = 33, 1, dpy      # 33 = ClientMessage
                m.window = int(win, 16)
                m.message_type = x.XInternAtom(dpy, b"_NET_RESTACK_WINDOW", 0)
                m.format = 32
                m.data[0], m.data[1], m.data[2] = 2, 0, 1   # source: pager, no sibling, Below
                mask = (1 << 20) | (1 << 19)  # SubstructureRedirect | SubstructureNotify
                sent = x.XSendEvent(dpy, x.XDefaultRootWindow(dpy), 0, mask,
                                    ctypes.byref(ev))
                x.XFlush(dpy)
                return "sent" if sent else "XSendEvent returned 0"
            finally:
                x.XCloseDisplay(dpy)
        except Exception as e:
            return f"error: {type(e).__name__}: {e}"

    def _x11_behind_all(self, wins: list[str], log: bool = False) -> bool:
        """
        Inputs: wins (list[str]) - this Chrome's X window ids.
        Output: bool - True when, in the window manager's stacking order
        (_NET_CLIENT_LIST_STACKING, bottom first), every one of them lies below every
        other normal window (the desktop and panels / docks are not counted). False
        when it is not so or the order cannot be read. log (bool) - print the order
        and the window that is in the way (_wdbg).
        """
        raw = self._x11_run("xprop", "-root", "_NET_CLIENT_LIST_STACKING")
        ids = [int(h, 16) for h in re.findall(r"0x[0-9a-fA-F]+", raw)]
        mine = {int(w, 16) for w in wins}
        if log:
            order = ", ".join(("*" if v in mine else "") + hex(v) for v in ids)
            self._wdbg(f"stacking order (bottom first, * = this Chrome): {order if order else repr(raw)}")
        if not ids or not mine & set(ids):
            if log:
                self._wdbg("  -> cannot judge: the order is empty or holds none of "
                           "this Chrome's windows")
            return False
        top_of_mine = max(i for i, v in enumerate(ids) if v in mine)
        for v in ids[:top_of_mine]:
            if v in mine:
                continue
            kind = self._x11_run("xprop", "-id", hex(v), "_NET_WM_WINDOW_TYPE")
            if "DESKTOP" not in kind and "DOCK" not in kind:
                if log:
                    title = self._x11_run("xprop", "-id", hex(v), "WM_NAME").strip()
                    self._wdbg(f"  -> NOT behind all: {hex(v)} ({title}; {kind.strip()}) "
                               "is below this Chrome's window")
                return False             # a normal window is still below one of ours
        if log:
            self._wdbg("  -> behind every other normal window")
        return True

    def _lower_window_sync(self) -> int:
        """
        Inputs: none.
        Output: int - how many Chrome windows were moved behind the others. Waits up
        to X11_WINDOW_WAIT_SEC for them to appear, moves each to the bottom of the
        stack (_x11_restack_bottom: not minimized, not pinned), gives the focus back
        to the window that had it before Chrome opened (self._prev_active_window),
        then checks the order (_x11_behind_all); only if the window manager ignored
        the request is the "always below" state set instead (wmctrl -b add,below).
        Blocking: run in a thread.
        """
        import time
        self._wdbg(f"lowering: waiting up to {self.X11_WINDOW_WAIT_SEC}s for this "
                   "Chrome's window")
        started = time.monotonic()
        deadline = started + self.X11_WINDOW_WAIT_SEC
        wins = self._x11_chrome_windows()
        while not wins and time.monotonic() < deadline:
            time.sleep(0.2)
            wins = self._x11_chrome_windows()
        if not wins:
            print(f"[{self._tag()}] No X11 window of this Chrome found after "
                  f"{self.X11_WINDOW_WAIT_SEC}s (wmctrl -l -p); cannot move it behind.")
            return 0
        self._wdbg(f"window(s) found after {time.monotonic() - started:.1f}s: {wins}")
        back = getattr(self, "_prev_active_window", None)
        self._wdbg(f"window to give the focus back to: {back}"
                   + (" (one of this Chrome's own: skipped)" if back in wins else ""))
        self._x11_behind_all(wins, log=True)
        settle_end = time.monotonic() + self.LOWER_SETTLE_SEC
        stable_since = None
        tries = 0
        while time.monotonic() < settle_end:
            if self._x11_behind_all(wins):
                stable_since = stable_since or time.monotonic()
                if time.monotonic() - stable_since >= self.LOWER_STABLE_SEC:
                    break                            # stayed at the bottom: done
            else:
                stable_since = None
                tries += 1
                for w in wins:
                    self._wdbg(f"try {tries}: _NET_RESTACK_WINDOW(Below) for {w}: "
                               f"{self._x11_restack_bottom(w)}")
                if back and back not in wins:
                    self._x11_run("wmctrl", "-i", "-a", back)
                    self._wdbg(f"try {tries}: focus given back to {back}; active now: "
                               f"{self._x11_active_window()}")
                time.sleep(0.3)                      # the window manager restacks
                self._x11_behind_all(wins, log=True)
                continue
            time.sleep(0.3)                          # the window manager restacks
            wins = self._x11_chrome_windows() or wins   # a window may be added late
        print(f"[{self._tag()}] Window(s) {', '.join(wins)}: moved to the bottom "
              f"{tries} time(s); behind the others now: {self._x11_behind_all(wins)}.")
        if not self._x11_behind_all(wins):
            print(f"[{self._tag()}] The window manager did not move the window to the "
                  "bottom; giving it the 'always below' state instead.")
            for w in wins:
                self._x11_run("wmctrl", "-i", "-r", w, "-b", "add,below")
                self._wdbg(f"{w} _NET_WM_STATE now: "
                           f"{self._x11_run('xprop', '-id', w, '_NET_WM_STATE').strip()}")
            self._x11_behind_all(wins, log=True)
        return len(wins)

    async def lower_window(self) -> bool:
        """
        Inputs: none.
        Output: bool - True when the window was put below every other window
        (_lower_window_sync); False when LOWER_WINDOW is off, headless, or it cannot
        be done here (the reason is printed once). Never raises.
        """
        import ctypes.util
        self._wdbg(f"lower_window: LOWER_WINDOW={self.LOWER_WINDOW}, headless={self.headless}, "
                   f"platform={sys.platform}, DISPLAY={os.environ.get('DISPLAY')!r}, "
                   f"WAYLAND_DISPLAY={os.environ.get('WAYLAND_DISPLAY')!r}, "
                   f"XDG_SESSION_TYPE={os.environ.get('XDG_SESSION_TYPE')!r}, "
                   f"wmctrl={shutil.which('wmctrl')}, xprop={shutil.which('xprop')}, "
                   f"libX11={ctypes.util.find_library('X11')}, x11_ok={self._x11_ok()}")
        if not self.LOWER_WINDOW or self.headless:
            return False
        if self._x11_ok():
            try:
                if await asyncio.to_thread(self._lower_window_sync):
                    return True
            except Exception as e:
                print(f"[{self._tag()}] Could not lower the browser window: {e}")
        if not getattr(self, "_lower_warned", False):
            self._lower_warned = True
            print(f"[{self._tag()}] Cannot put the browser window behind the others "
                  "here (needs Linux/X11 with wmctrl and xprop: sudo apt install wmctrl "
                  "x11-utils; a native Wayland Chrome cannot be lowered); moving it "
                  "off-screen instead.")
        return False

    async def _unlower_window(self) -> None:
        """
        Inputs: none.
        Output: None. Takes the "below" state off this Chrome's windows again (so it
        can come in front, e.g. to sign in). Never raises.
        """
        if not self._x11_ok():
            return
        def run():
            """Inputs: none. Output: None - wmctrl -b remove,below on each window."""
            for w in self._x11_chrome_windows():
                self._x11_run("wmctrl", "-i", "-r", w, "-b", "remove,below")
        try:
            await asyncio.to_thread(run)
        except Exception:
            pass
    KEEP_VISIBLE_CHECK_SEC = 3     # keep_visible: most often the page's visibility is read

    async def _window_cdp(self, method: str, bounds: dict | None = None) -> dict | None:
        """
        Inputs: method (str) - "get" (Browser.getWindowBounds) or "set"
        (Browser.setWindowBounds); bounds (dict|None) - the bounds to set.
        Output: dict | None - "get": the window's bounds; "set": {} once set; None when
        headless, there is no page or the browser cannot do it (printed). Never raises.
        """
        if self.headless or self.page is None or self.context is None:
            return None
        try:
            cdp = await self.context.new_cdp_session(self.page)
            try:
                win = await cdp.send("Browser.getWindowForTarget")
                if method == "get":
                    return win.get("bounds") or {}
                await cdp.send("Browser.setWindowBounds",
                               {"windowId": win["windowId"], "bounds": bounds or {}})
                return {}
            finally:
                await cdp.detach()
        except Exception as e:
            print(f"[{self._tag()}] Could not {method} the browser window bounds "
                  f"({bounds}): {e}")
            return None

    async def set_window_state(self, state: str) -> bool:
        """
        Inputs: state (str) - "minimized", "normal", "maximized" or "fullscreen".
        Output: bool - True when the window holding this session's tab was set to it
        (CDP Browser.setWindowBounds). Nothing (False) when headless or the browser
        cannot do it. Never raises.
        """
        return await self._window_cdp("set", {"windowState": state}) is not None

    async def _page_visibility(self) -> str | None:
        """
        Inputs: none.
        Output: str | None - the page's document.visibilityState ("visible" /
        "hidden"), None when it cannot be read within 3 s. Never raises.
        """
        try:
            return await asyncio.wait_for(
                self.page.evaluate("() => document.visibilityState"), timeout=3)
        except Exception:
            return None

    async def hide_window(self) -> None:
        """
        Inputs: none.
        Output: None. With BACKGROUND_WINDOW: keeps the session's Chrome window drawing
        but out of the way - normal state (never minimized, see BACKGROUND_WINDOW),
        put below every other window (lower_window), or, where that cannot be done,
        moved to PARK_WINDOW_BOUNDS. Its bounds before the first park are kept for
        show_window. Never raises.
        """
        self._wdbg(f"hide_window: BACKGROUND_WINDOW={self.BACKGROUND_WINDOW}, "
                   f"headless={self.headless}, page is {await self._page_visibility()}")
        if not self.BACKGROUND_WINDOW or self.headless:
            return
        if getattr(self, "_window_home", None) is None:
            home = await self._window_cdp("get")
            self._wdbg(f"window bounds before parking (CDP): {home}")
            if home and home.get("windowState", "normal") == "normal":
                self._window_home = {k: home[k] for k in ("left", "top", "width", "height")
                                     if k in home}
        if not await self.set_window_state("normal"):     # leave a minimized state first
            self._wdbg("could not set the window to normal (CDP); stopping here")
            return
        self._wdbg("window set to normal (CDP)")
        if await self.lower_window():
            where = "behind the other windows"
        elif self.PARK_WINDOW_BOUNDS:
            await self._window_cdp("set", dict(self.PARK_WINDOW_BOUNDS))
            where = "off-screen"
        else:
            where = "where it is"
        print(f"[{self._tag()}] Browser window kept {where}, not minimized "
              f"(BACKGROUND_WINDOW; page is {await self._page_visibility()}).")

    async def show_window(self) -> None:
        """
        Inputs: none.
        Output: None. Puts the parked window back where it was before hide_window (or
        at 0,0) in the normal state and brings the tab to the front, so you can use it
        (sign in). Never raises.
        """
        await self.set_window_state("normal")
        await self._unlower_window()
        home = getattr(self, "_window_home", None) or {"left": 0, "top": 0}
        await self._window_cdp("set", dict(home))
        try:
            await asyncio.wait_for(self.page.bring_to_front(), timeout=5)
        except Exception:
            pass

    async def keep_visible(self) -> None:
        """
        Inputs: none.
        Output: None. With BACKGROUND_WINDOW in a windowed browser, at most every
        KEEP_VISIBLE_CHECK_SEC: when the page reports "hidden" (its window was
        minimized, or its tab is not the active one of its window), parks the window
        again (hide_window); if it is still hidden then, makes the tab the active one
        (page.bring_to_front - this may raise the window once). Also (in every mode)
        turns focus emulation on again if the page lost its focus (ensure_focus).
        Never raises.
        """
        if self.page is None:
            return
        await self.ensure_focus()
        if not self.BACKGROUND_WINDOW or self.headless:
            return
        loop = asyncio.get_running_loop()
        if loop.time() - getattr(self, "_visible_checked", -1e9) < self.KEEP_VISIBLE_CHECK_SEC:
            return
        self._visible_checked = loop.time()
        if await self._page_visibility() != "hidden":
            return
        print(f"[{self._tag()}] The page is hidden (window minimized or tab in the "
              "background), so the site stops drawing; parking the window instead.")
        await self.hide_window()
        if await self._page_visibility() == "hidden":
            print(f"[{self._tag()}] Still hidden: making this tab the active one.")
            try:
                await asyncio.wait_for(self.page.bring_to_front(), timeout=5)
            except Exception:
                pass
            await self.hide_window()

    async def raise_tab(self) -> None:
        """
        Inputs: none.
        Output: None. Brings the session's tab to the front (page.bring_to_front, at most
        5 s), which also raises its window. With BACKGROUND_WINDOW in a windowed
        browser it only makes sure the page is still drawn (keep_visible), so the
        window stays out of the way. Either way the page is made to act focused first
        (ensure_focus), since pasting the prompt and the Copy buttons need it. Never
        raises.
        """
        await self.ensure_focus(force=True)
        if self.BACKGROUND_WINDOW and not self.headless:
            await self.keep_visible()
            return
        try:
            await asyncio.wait_for(self.page.bring_to_front(), timeout=5)
        except Exception:
            pass

    async def _new_window_page(self):
        """
        Inputs: none (uses self.browser and self.context, CDP-connected).
        Output: Page - a new blank tab in a NEW window of its own (CDP
        Target.createTarget newWindow), so it is the active tab there and never hidden
        behind another session's tab. Falls back to context.new_page() (a tab in an
        existing window) when that fails.
        """
        try:
            cdp = await self.browser.new_browser_cdp_session()
            try:
                async with self.context.expect_page(timeout=10000) as info:
                    await cdp.send("Target.createTarget",
                                   {"url": "about:blank", "newWindow": True})
                return await info.value
            finally:
                await cdp.detach()
        except Exception as e:
            print(f"[{self._tag()}] Could not open a window of its own ({e}); "
                  "using a new tab.")
            return await self.context.new_page()

    async def open_browser(self, login: bool, host: str, tag: str,
                           extra_args=()) -> None:
        """
        Inputs: login (bool) - True = persistent Chrome profile over CDP (keeps the
        sign-in; needs self.profile_dir and self.debug_port), False = fresh
        Chromium; host (str) - site host, used to reuse an open tab
        ("chatgpt.com"); tag (str) - log prefix ("ChatGPT"); extra_args
        (iterable[str]) - more Chrome switches (login mode only), added after CHROME_EXTRA_ARGS.
        Output: None. Starts Playwright and sets self.playwright, self.browser,
        self.context, self.page and (login mode) self.chrome_process, all honouring
        self.headless. Stops Playwright again and re-raises if start-up fails.
        """
        # The window you are working in now: it gets the focus back once the new
        # Chrome window has been put behind it (lower_window).
        self._prev_active_window = await asyncio.to_thread(self._x11_active_window)
        self._wdbg(f"open_browser: active window before Chrome opens: "
                   f"{self._prev_active_window}")
        self.playwright = await async_playwright().start()
        try:
            if login:
                args = list(self.CHROME_EXTRA_ARGS)
                args += [a for a in extra_args if a not in args]
                # One session at a time starts / attaches to this port's Chrome.
                lock = self._chrome_port_lock(self.debug_port)
                await asyncio.to_thread(lock.acquire)
                try:
                    self.chrome_process, self.browser = await self.start_chrome(
                        tag, args)
                    self.context = self.browser.contexts[0]
                    first = self._register_chrome()
                    # Every session works in its OWN tab: the first session of this
                    # Chrome may use a blank tab (a new Chrome's start tab); a tab already
                    # on the site is never taken (pick_page), every other case opens a new
                    # one - in a window of its own, so it is never a hidden background tab.
                    self.page = ((self.pick_page(self.context, host) if first else None)
                                 or await self._new_window_page())
                finally:
                    lock.release()
                # Always (not only headless): a page that does not think it has focus
                # cannot use the clipboard, so a Copy button in a background tab or a
                # covered window would copy nothing.
                await self.emulate_focus(self.context)
            else:
                self.browser, self.context = await self.launch_browser()
                self.page = await self.context.new_page()
            await self.hide_window()            # behind every other window (BACKGROUND_WINDOW)
        except Exception:
            self._release_chrome()
            await self.playwright.stop()
            self.playwright = None
            raise

    async def _initialize_provider(self):
        """
        Inputs: none.
        Output: None. Starts Playwright and opens the site (open_browser: persistent
        Chrome over CDP when self.login, else a fresh Chromium; both honour
        self.headless), goes to START_URL (else BASE_URL) and, when self.login or
        LOGIN_ALWAYS, waits until it is signed in (_wait_for_login). Sessions that
        need more after start-up (Claude's project mode) extend it.
        """
        tag = self._tag()
        await self.open_browser(login=self.login, host=self.HOST, tag=tag)
        print(f"[{tag}] Navigating to {tag}...")
        await self.page.goto(self.START_URL or self.BASE_URL, wait_until="domcontentloaded")
        if self.BACKGROUND_WINDOW:      # loading the site can bring the window up again
            self._wdbg("site loaded: lowering the window once more")
            await self.lower_window()
        if self.login or self.LOGIN_ALWAYS:
            await self._wait_for_login()
        print(f"[{tag}] Session active.")

    # ------------------------------------------------------------------
    # Login wait (_initialize_provider calls _wait_for_login after opening the site)
    # ------------------------------------------------------------------
    LOGIN_WAIT_SEC = 300            # windowed: time given to log in by hand
    LOGIN_POLL_SEC = 1              # seconds between is_logged_in() checks
    HEADLESS_LOGIN_GRACE_SEC = 20   # headless: time for the page to show it is logged in
    # Windowed: seconds the page may stay logged out before the "please log in" tip
    # appears, so a page that is still loading does not flash it.
    LOGIN_TIP_DELAY_SEC = 3
    # The tip shown in the LLM's own page (the status overlay, top right) while the
    # run waits for a sign-in; {tag} = "Gemini", "Claude", ...
    LOGIN_TIP = ("🔐 Please log in to {tag} in this window - the run continues by "
                 "itself once you are logged in ({left}s left).")
    LOGIN_DONE_TIP = "✅ Logged in to {tag} - continuing..."

    async def _wait_for_login(self, tag: str | None = None) -> None:
        """
        Inputs: tag (str|None) - log prefix ("ChatGPT"); None = _tag(). Uses
        is_logged_in(), self.headless and self.login_wait_sec when a session sets it
        (else LOGIN_WAIT_SEC).
        Output: None once is_logged_in() is True, checked every LOGIN_POLL_SEC.
        Windowed: once the page has been logged out for LOGIN_TIP_DELAY_SEC it prints
        "Not logged in" and shows LOGIN_TIP in the page's status overlay (top right),
        drawn again on every check - so it comes back after the site sends the window
        to its sign-in page - with the seconds left; then waits up to login_wait_sec
        for the person to log in in the window (first run with a fresh profile, or a
        profile that was logged out). After the sign-in the overlay says
        LOGIN_DONE_TIP. Headless: gives the page HEADLESS_LOGIN_GRACE_SEC, then raises
        RuntimeError, since there is no window to log in. Raises RuntimeError on
        timeout or when the session stops.
        """
        tag = tag or self._tag()
        limit = (self.HEADLESS_LOGIN_GRACE_SEC if self.headless
                 else getattr(self, "login_wait_sec", None) or self.LOGIN_WAIT_SEC)
        loop = asyncio.get_running_loop()
        start = loop.time()
        deadline = start + limit
        announced = False

        while True:
            self.ensure_running()
            try:
                if await self.is_logged_in():
                    break
            except Exception:
                pass                      # page still loading or navigating
            now = loop.time()
            if now >= deadline:
                if self.headless:
                    raise RuntimeError(
                        f"{tag} is not logged in, and a headless browser has no window "
                        "to log in. Run once with headless off and login on, log in, "
                        "then headless runs reuse the saved profile.")
                await self.update_overlay(f"Timed out waiting for the {tag} login.",
                                          color=self.OVERLAY_FAIL)
                raise RuntimeError(f"Timed out after {limit:g}s waiting for {tag} login.")
            if not self.headless and now - start >= self.LOGIN_TIP_DELAY_SEC:
                if not announced:
                    print(f"[{tag}] Not logged in - please log in in the browser window "
                          f"(waiting up to {limit:g}s)...")
                    announced = True
                    if self.BACKGROUND_WINDOW:       # you need to see it to sign in
                        await self.show_window()
                await self.update_overlay(
                    self.LOGIN_TIP.format(tag=tag, left=max(int(deadline - now), 0)),
                    color=self.OVERLAY_WAIT)
            await asyncio.sleep(self.LOGIN_POLL_SEC)

        if announced:
            print(f"[{tag}] Logged in.")
            await self.update_overlay(self.LOGIN_DONE_TIP.format(tag=tag),
                                      color=self.OVERLAY_OK)
            # Logging in may reload the page into a different layout.
            await self.page.wait_for_timeout(1500)
            await self.hide_window()            # back behind the other windows

    # ------------------------------------------------------------------
    # Composer (every session's message box)
    # ------------------------------------------------------------------
    # COMPOSER_SELECTORS (set per session) are tried in order; only VISIBLE matches
    # count, so a hidden duplicate (Quill's div.ql-clipboard) is never picked. Of the
    # visible matches of a selector, COMPOSER_PICK chooses the "first" or the "last".
    COMPOSER_SELECTORS: list[str] = []
    COMPOSER_PICK = "first"
    COMPOSER_FIND_SEC = 30          # get_composer keeps looking this long
    COMPOSER_TRY_MS = 1000          # wait per selector and round
    COMPOSER_READY_TIMEOUT_SEC = 60 # wait_composer_ready: wait for visible + editable

    def _composer_hint(self) -> str:
        """
        Inputs: none.
        Output: str - extra text for the "composer not found" error (e.g. "the browser
        is on the sign-in page"); "" = none. Sessions override it.
        """
        return ""

    async def get_composer(self):
        """
        Inputs: none.
        Output: Locator - the visible message box: the COMPOSER_PICK ("first" or
        "last") VISIBLE match of the first COMPOSER_SELECTORS entry that has one. All
        selectors are tried in turn (COMPOSER_TRY_MS each), again and again, for up to
        COMPOSER_FIND_SEC; the tab is brought to the front after the first round (a
        background tab may not render). Raises RuntimeError with the URL, the hint
        (_composer_hint) and the last error when none shows up, or as soon as the
        session stops.
        """
        self.ensure_running()
        tag = self._tag()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.COMPOSER_FIND_SEC
        last_error = None
        rounds = 0
        while True:
            for selector in self.COMPOSER_SELECTORS:
                try:
                    # ">> visible=true" keeps only visible matches, so the pick can never
                    # be a hidden contenteditable that wait_for(visible) would wait on.
                    matches = self.page.locator(f"{selector} >> visible=true")
                    locator = matches.last if self.COMPOSER_PICK == "last" else matches.first
                    await locator.wait_for(state="visible", timeout=self.COMPOSER_TRY_MS)
                    print(f"[{tag}] Composer found: {selector}")
                    return locator
                except Exception as exc:
                    last_error = exc
            rounds += 1
            self.ensure_running()
            if loop.time() >= deadline:
                break
            if rounds == 1:
                print(f"[{tag}] Composer not visible yet; still looking "
                      f"(up to {self.COMPOSER_FIND_SEC}s).")
                await self.raise_tab()      # nothing with BACKGROUND_WINDOW
            await asyncio.sleep(0.5)

        hint = self._composer_hint()
        raise RuntimeError(
            f"{tag} composer not found{f' ({hint})' if hint else ''}. "
            f"Current URL: {self.page.url}. "
            f"Last error: {last_error}"
        )

    async def wait_composer_ready(self, composer) -> None:
        """
        Inputs: composer (Locator) - the message box.
        Output: None once it is visible and editable, checked every second for up to
        COMPOSER_READY_TIMEOUT_SEC. Raises RuntimeError after that.
        """
        for _ in range(self.COMPOSER_READY_TIMEOUT_SEC):
            try:
                if await composer.is_visible() and await composer.is_editable():
                    return
            except Exception:
                pass
            await asyncio.sleep(1)
        raise RuntimeError(
            f"{self._tag()} composer did not become ready for the next prompt.")

    # ------------------------------------------------------------------
    # Prompt insertion (used by every session's send_prompt)
    # ------------------------------------------------------------------
    # Extra switches for every Chrome the sessions start: a background / covered tab
    # must keep drawing frames, or Playwright's action checks (fill, click) wait until
    # they time out. Only applied when the code starts Chrome itself; a Chrome that
    # was already open keeps the switches it was started with.
    CHROME_EXTRA_ARGS = (
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
        "--disable-backgrounding-occluded-windows",
    )
    # Every prompt goes in by CHUNKED PASTE only (no fill(), no keyboard.insert_text).
    # The prompt is cut into pieces of at most PASTE_CHUNK_CHARS characters, at line
    # breaks where possible (_split_chunks); the composer is cleared once
    # (CLEAR_COMPOSER_JS), then each piece is pasted at the END of the composer with
    # one synthetic paste event (APPEND_PASTE_JS). Each piece is one small editor
    # transaction, so a long prompt never keeps the page's main thread busy for long
    # (one huge fill() froze ChatGPT's ProseMirror editor), and a site that turns ONE
    # big paste into an attachment keeps short pieces as text. Every page call has a
    # time limit (PASTE_EVAL_TIMEOUT_MS), so a frozen page fails within seconds
    # instead of after Playwright's 30 s default. Only the composer's length comes
    # back from the page, never the text.
    PASTE_CHUNK_CHARS = 3000        # most characters per pasted piece
    PASTE_CHUNK_PAUSE_SEC = 0.15    # pause between pieces, so the page can render
    PASTE_EVAL_TIMEOUT_MS = 8000    # most time one page call (clear / paste) may take
    COMPOSER_READ_TIMEOUT_MS = 5000 # most time reading the composer's text / length may take
    INSERT_MIN_RATIO = 0.9      # the composer must hold this share of the prompt
    # A piece that falls short because it added (almost) nothing - an insertText /
    # paste that no-op'd on a stale selection after the editor re-rendered - is
    # re-inserted this many times before the insertion is given up on. A piece that
    # landed only partly is NOT retried (re-appending it would duplicate text).
    PASTE_PIECE_RETRIES = 3
    # Seconds a paste may take to show up in the composer. Some editors apply a paste
    # after the event (Quill, Gemini's prompt box, does it on a timer), so the length
    # is polled this long before the piece is judged not to have landed.
    PASTE_SETTLE_SEC = 3.0
    # True: each piece goes in as a synthetic paste event (execCommand('insertText')
    # only when no editor takes it). False: straight execCommand('insertText'), no
    # paste event at all - for sites that turn a paste into an attachment however
    # short the piece is (claude.ai does it once the composer is long enough).
    PASTE_EVENT = True

    # Hard cap on the characters of ONE message (the composer). A logical message
    # longer than this is cut into whole-line parts, each its own send, through the
    # wait protocol (send_capped), so no single message ever exceeds it; the length
    # counted is the WHOLE message (task / error text, hierarchy, file content and
    # notes), not only file content. Enforced for EVERY session in one place: the
    # send_prompt wrapper of _install_chat_logging.
    COMPOSER_MAX_CHARS = 12_000
    _capping = False            # True while send_capped is sending the parts

    # composer -> characters left in it (whitespace not counted). Empties the
    # composer: textarea / input through the native value setter (so React sees the
    # change) + one input event; contenteditable by selecting its content and
    # execCommand('delete'), only when it holds text (no key is pressed, and an
    # empty editor is left alone).
    CLEAR_COMPOSER_JS = r"""
        e => {
            const count = () => ((e.value !== undefined ? e.value : e.innerText) || '')
                .replace(/\s+/g, '').length;
            e.focus();
            if (typeof e.value === 'string') {
                if (e.value) {
                    const proto = e instanceof HTMLTextAreaElement
                        ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
                    Object.getOwnPropertyDescriptor(proto, 'value').set.call(e, '');
                    e.dispatchEvent(new Event('input', {bubbles: true}));
                }
                return count();
            }
            if (count()) {
                const sel = window.getSelection();
                const range = document.createRange();
                range.selectNodeContents(e);
                sel.removeAllRanges();
                sel.addRange(range);
                document.execCommand('delete');
            }
            return count();
        }
        """

    # (composer, [text, usePaste]) -> {len, handled}: adds text at the END of the
    # composer (does not replace). textarea / input: the native value setter with
    # value + text and one input event. contenteditable: puts the cursor after the
    # last character (inside the last text node, or before a trailing <br>); with
    # usePaste it dispatches a paste event carrying text/plain and, if no editor
    # handled it, uses execCommand('insertText'); without usePaste only
    # execCommand('insertText'). len = characters in the composer afterwards,
    # whitespace not counted (editors turn line breaks into paragraphs); handled =
    # the editor may still be applying the text (it took the paste event, or the
    # text went in by insertText).
    APPEND_PASTE_JS = r"""
        (e, [text, usePaste]) => {
            const count = () => ((e.value !== undefined ? e.value : e.innerText) || '')
                .replace(/\s+/g, '').length;
            e.focus();
            if (typeof e.value === 'string') {
                const proto = e instanceof HTMLTextAreaElement
                    ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
                Object.getOwnPropertyDescriptor(proto, 'value').set.call(e, e.value + text);
                e.dispatchEvent(new Event('input', {bubbles: true}));
                return {len: count(), handled: true};
            }
            let n = e;
            while (n.lastChild) n = n.lastChild;
            const range = document.createRange();
            if (n.nodeType === Node.TEXT_NODE) range.setStart(n, n.length);
            else if (n === e) range.setStart(e, 0);
            else range.setStartBefore(n);          // e.g. a trailing <br>
            range.collapse(true);
            const sel = window.getSelection();
            sel.removeAllRanges();
            sel.addRange(range);
            if (!usePaste) {
                document.execCommand('insertText', false, text);
                return {len: count(), handled: true};
            }
            const dt = new DataTransfer();
            dt.setData('text/plain', text);
            const ev = new ClipboardEvent('paste',
                {clipboardData: dt, bubbles: true, cancelable: true});
            e.dispatchEvent(ev);
            const handled = ev.defaultPrevented;
            if (!handled) document.execCommand('insertText', false, text);
            return {len: count(), handled: handled};
        }
        """

    # composer -> characters in it, whitespace not counted (only a number comes back).
    COMPOSER_LEN_JS = r"""
        e => ((e.value !== undefined ? e.value : e.innerText) || '')
            .replace(/\s+/g, '').length
        """

    @staticmethod
    def _nonspace_len(text: str) -> int:
        """
        Inputs: text (str).
        Output: int - its characters that are not whitespace, counted without
        building a second copy of the text.
        """
        return len(text) - sum(text.count(c) for c in " \t\n\r\f\v ")

    async def _composer_text(self, composer) -> str:
        """
        Inputs: composer (Locator) - the message composer (contenteditable or textarea).
        Output: str - the text in it, stripped ("" if it cannot be read within
        COMPOSER_READ_TIMEOUT_MS, e.g. on a frozen page).
        """
        try:
            return (await composer.evaluate(
                "e => (e.value !== undefined ? e.value : e.innerText) || ''",
                timeout=self.COMPOSER_READ_TIMEOUT_MS)).strip()
        except Exception:
            return ""

    async def _composer_len(self, composer) -> int:
        """
        Inputs: composer (Locator) - the message composer.
        Output: int - characters in it, whitespace not counted (0 if it cannot be
        read within COMPOSER_READ_TIMEOUT_MS). Only the number is sent back from the
        page, not the text.
        """
        try:
            return int(await composer.evaluate(self.COMPOSER_LEN_JS,
                                               timeout=self.COMPOSER_READ_TIMEOUT_MS))
        except Exception:
            return 0

    @staticmethod
    def _split_chunks(text: str, size: int) -> list[str]:
        """
        Inputs: text (str) - the prompt; size (int) - most characters per piece (>= 1).
        Output: list[str] - pieces that join back to exactly `text`, in order. Each
        piece is made of whole lines (cut after a line break) as long as they fit in
        `size`; a single line longer than `size` is cut into `size`-long pieces (never
        between a CR and its LF). An empty text gives [].
        """
        size = max(int(size), 1)
        chunks, buf = [], ""
        for line in text.splitlines(keepends=True):
            while len(line) > size:
                if buf:
                    chunks.append(buf)
                    buf = ""
                cut = size - 1 if size > 1 and line[size - 1] == "\r" else size
                chunks.append(line[:cut])
                line = line[cut:]
            if buf and len(buf) + len(line) > size:
                chunks.append(buf)
                buf = ""
            buf += line
        if buf:
            chunks.append(buf)
        return chunks

    def _log_insert(self, method: str, prompt_text: str, started: float,
                    note: str = "") -> None:
        """
        Inputs: method (str) - how the prompt went in ("chunked paste");
        prompt_text (str); started (float) - loop time when the insertion began;
        note (str) - extra text for the log line.
        Output: None. Prints one line per prompt, e.g. "[Gemini] Prompt inserted with
        chunked paste (14,812 chars, 0.41s), 4 piece(s).", and keeps the method in
        self.last_insert_method.
        """
        took = asyncio.get_running_loop().time() - started
        self.last_insert_method = method
        print(f"[{self._tag()}] Prompt inserted with {method} "
              f"({len(prompt_text):,} chars, {took:.2f}s){note}.")

    async def _insert_prompt(self, composer, prompt_text: str):
        """
        Inputs: composer (Locator) - the message composer; prompt_text (str).
        Output: Locator - the composer, now holding exactly the prompt (whatever was
        in it before is removed). The only way a prompt goes in, for every session:
        brings the tab to the front, clears the composer once (CLEAR_COMPOSER_JS),
        then pastes the prompt piece by piece (_split_chunks, PASTE_CHUNK_CHARS each)
        at the end of the composer (APPEND_PASTE_JS), PASTE_CHUNK_PAUSE_SEC apart.
        After every piece the composer must hold at least INSERT_MIN_RATIO of the
        characters pasted so far (whitespace ignored; an editor that took the paste
        event gets PASTE_SETTLE_SEC to apply it). No fill(), no keyboard input.
        Raises RuntimeError when the composer cannot be cleared, a paste errors or
        takes longer than PASTE_EVAL_TIMEOUT_MS (a frozen page), or a piece does not
        land (the site may have turned it into an attachment: lower
        PASTE_CHUNK_CHARS). The result is logged (_log_insert).
        """
        tag = self._tag()
        loop = asyncio.get_running_loop()
        started = loop.time()
        await self.raise_tab()              # nothing with BACKGROUND_WINDOW

        try:
            await composer.evaluate(self.CLEAR_COMPOSER_JS,
                                    timeout=self.PASTE_EVAL_TIMEOUT_MS)
        except Exception as exc:
            raise RuntimeError(
                f"Could not clear the {tag} composer before pasting the prompt "
                f"({type(exc).__name__}: {exc}); the page may be frozen. "
                f"Current URL: {self.page.url}") from exc

        chunks = self._split_chunks(prompt_text, self.PASTE_CHUNK_CHARS)
        expected = got = 0
        for i, chunk in enumerate(chunks, 1):
            self.ensure_running()
            need = self._nonspace_len(chunk)
            expected += need
            # Try the piece, re-inserting it when it added (almost) nothing (a no-op on
            # a stale selection); `got` holds the composer's non-space length so far.
            for attempt in range(1, self.PASTE_PIECE_RETRIES + 2):
                before = got
                try:
                    res = await composer.evaluate(self.APPEND_PASTE_JS,
                                                  [chunk, bool(self.PASTE_EVENT)],
                                                  timeout=self.PASTE_EVAL_TIMEOUT_MS)
                except Exception as exc:
                    raise RuntimeError(
                        f"Pasting piece {i}/{len(chunks)} into the {tag} composer failed "
                        f"({type(exc).__name__}: {exc}); the page may be frozen. "
                        f"Current URL: {self.page.url}") from exc

                got = int((res or {}).get("len") or 0)
                if got < self.INSERT_MIN_RATIO * expected and (res or {}).get("handled"):
                    # The editor took the paste event: it may apply it a moment later.
                    deadline = loop.time() + self.PASTE_SETTLE_SEC
                    while got < self.INSERT_MIN_RATIO * expected and loop.time() < deadline:
                        await asyncio.sleep(0.1)
                        got = max(got, await self._composer_len(composer))
                if got >= self.INSERT_MIN_RATIO * expected:
                    break                      # the piece landed
                # Retry only when this attempt added (almost) nothing, so re-appending
                # the same chunk cannot duplicate text; a partial landing is not retried.
                if got - before > need * 0.5 or attempt > self.PASTE_PIECE_RETRIES:
                    break
                print(f"[{tag}] Piece {i}/{len(chunks)} did not register "
                      f"(attempt {attempt}/{self.PASTE_PIECE_RETRIES}); re-inserting.")
                await asyncio.sleep(self.PASTE_CHUNK_PAUSE_SEC)
            if got < self.INSERT_MIN_RATIO * expected:
                raise RuntimeError(
                    f"Piece {i}/{len(chunks)} of the prompt did not land in the {tag} "
                    f"composer ({got}/{expected} chars so far; the site may have turned "
                    f"it into an attachment - lower {self.__class__.__name__}"
                    f".PASTE_CHUNK_CHARS, now {self.PASTE_CHUNK_CHARS}"
                    + (f", or set {self.__class__.__name__}.PASTE_EVENT = False"
                       if self.PASTE_EVENT else "")
                    + f"). "
                    f"Current URL: {self.page.url}")
            if i < len(chunks):
                await asyncio.sleep(self.PASTE_CHUNK_PAUSE_SEC)

        self._log_insert("chunked paste", prompt_text, started,
                         note=f", {len(chunks)} piece(s)")
        return composer

    # ------------------------------------------------------------------
    # Provider hooks
    # ------------------------------------------------------------------

    @abstractmethod
    async def is_logged_in(self) -> bool:
        """Inputs: none. Output: bool - whether the provider is logged in."""
        raise NotImplementedError

    @abstractmethod
    async def send_prompt(self, prompt_text: str) -> str:
        """Inputs: prompt_text (str). Output: str - the provider's response."""
        raise NotImplementedError

    @abstractmethod
    async def get_response(self) -> str:
        """Inputs: none. Output: str - the latest provider response."""
        raise NotImplementedError

    @abstractmethod
    async def delete_current_chat_from_recents(self):
        """
        Inputs: none. Output: None on success. Deletes the open chat through the
        site's own UI; raises RuntimeError at the step that fails.
        """
        raise NotImplementedError

    # ------------------------------------------------------------------
    # Chat addresses: id <-> URL, and the resume token log/<chat title>/meta.json
    # ------------------------------------------------------------------

    # Class methods: they only read CHAT_ID_RE, so the GUI can call them on a session
    # class without starting a bot (ClaudeSession.chat_id_from_url(url)); bot.method()
    # works as before.
    @classmethod
    def chat_id_from_url(cls, url: str | None) -> str | None:
        """Inputs: url (str|None). Output: str|None - the chat id, or None if url is not a chat."""
        if not cls.CHAT_ID_RE:
            return None
        m = cls.CHAT_ID_RE.search(urlparse(url or "").path)   # path only: no ?query / #frag
        return m.group(1) if m else None

    @classmethod
    def is_chat_url(cls, url):
        """Inputs: url (str|None). Output: bool - url opens one chat."""
        return cls.chat_id_from_url(url) is not None

    def chat_url_for(self, urlid: str, token: dict | None = None) -> str:
        """
        Inputs: urlid (str) - a chat id; token (dict|None) - the resume token it came
        from (Gemini reads its "kind").
        Output: str - the chat's full URL: BASE_URL + CHAT_URL_PATH with the id.
        Raises NotImplementedError when the session has no CHAT_URL_PATH.
        """
        if not self.CHAT_URL_PATH:
            raise NotImplementedError(f"{self.__class__.__name__} has no CHAT_URL_PATH")
        return self.BASE_URL + self.CHAT_URL_PATH.format(id=urlid)

    def _current_chat_id(self) -> str:
        """
        Inputs: none (uses self.page.url).
        Output: str - the id of the chat open now (chat_id_from_url). Raises
        RuntimeError when the page is not on a chat.
        """
        chat_id = self.chat_id_from_url(self.page.url)
        if not chat_id:
            raise RuntimeError(
                "Cannot delete the current conversation: "
                f"the current URL is not a conversation URL: {self.page.url}")
        return chat_id

    def _token_extra(self) -> dict:
        """
        Inputs: none.
        Output: dict - session-specific keys _save_chat_token adds to the resume token
        (Gemini: "kind"); {} = none.
        """
        return {}

    async def _save_chat_token(self, chat_title: str) -> bool:
        """
        Inputs: chat_title (str).
        Output: bool - True when the chat open now was written to the resume token
        log/<chat_title>/meta.json (atomically, other keys kept): "urlid" (the chat
        resumed next time), "urlids" (every chat of this title, oldest first - a full
        ChatGPT chat is replaced by a new one, and all of them are deleted at the end),
        "round_idx" and _token_extra(), plus "last_task_text" / "last_task_urlid" (the
        task this chat was last given, and the chat it belongs to) when known; a task
        text saved for another chat is dropped. The URL is also recorded in chat_urls.
        False when the URL holds no chat id or the file cannot be written.
        """
        self.ensure_running()
        tag = self._tag()
        urlid = self.chat_id_from_url(self.page.url)
        if not urlid:
            print(f"[{tag}] No conversation ID in current URL.")
            return False

        path = self._token_path(chat_title)
        token = self._read_token(chat_title)
        urlids = [u for u in (token.get("urlids") or []) if u]
        if not urlids and token.get("urlid"):
            urlids = [token["urlid"]]              # token written before the list
        token["urlids"] = [u for u in urlids if u != urlid] + [urlid]   # this one last
        token["urlid"] = urlid
        token["round_idx"] = self.round_idx
        if token.get("last_task_urlid") != urlid:      # saved for another chat
            token.pop("last_task_text", None)
            token.pop("last_task_urlid", None)
        if self.last_task_text:
            token["last_task_text"] = self.last_task_text
            token["last_task_urlid"] = urlid
        token.update(self._token_extra())
        self.remember_chat_url(self.page.url)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._atomic_write_json(path, token)
        except OSError as e:
            print(f"[{tag}] Could not save chat token: {e}")
            return False
        print(f"[{tag}] Saved chat '{chat_title}' with ID '{urlid}'.")
        return True

    async def _resume_chat(self, chat_title: str) -> bool:
        """
        Inputs: chat_title (str).
        Output: bool - True when the resume token log/<chat_title>/meta.json names a
        chat (its newest "urlids" entry, else "urlid") and, after opening it and
        waiting CHECK_REDIRECT_TIMEOUT_MS (a deleted chat redirects away), the page is
        still on that chat (same chat id). Every chat of the token is then recorded in
        chat_urls, so the delete at the end removes the older ones too. False (with a
        message) otherwise; never raises.
        """
        self.ensure_running()
        tag = self._tag()
        token = self._read_token(chat_title)
        if not token:
            print(f"[{tag}] No saved chat found for '{chat_title}'.")
            return False
        urlids = [u for u in (token.get("urlids") or []) if u]
        urlid = urlids[-1] if urlids else token.get("urlid")
        if not urlid:
            print(f"[{tag}] No conversation ID found for '{chat_title}'.")
            return False
        if urlid not in urlids:
            urlids.append(urlid)

        try:
            url = self.chat_url_for(urlid, token)
            print(f"[{tag}] Resuming chat '{chat_title}': {url}")
            await self.page.goto(url, wait_until="domcontentloaded")
            await self.page.wait_for_timeout(self.CHECK_REDIRECT_TIMEOUT_MS)
        except Exception as e:
            print(f"[{tag}] Could not resume chat '{chat_title}': {e}")
            return False

        if self.chat_id_from_url(self.page.url) != urlid:
            print(f"[{tag}] Saved chat '{chat_title}' is no longer valid.")
            return False
        print(f"[{tag}] Chat '{chat_title}' resumed.")
        for old in urlids:
            self.remember_chat_url(self.chat_url_for(old, token))
        return True

    async def _goto_and_check(self, url: str) -> bool:
        """
        Inputs: url (str) - a chat URL.
        Output: bool - True when, after opening url and waiting
        CHECK_REDIRECT_TIMEOUT_MS, the page is still on url's path; False when the
        site redirected elsewhere (a deleted or inaccessible chat). Raises what goto
        raises.
        """
        await self.page.goto(url, wait_until="domcontentloaded")
        await self.page.wait_for_timeout(self.CHECK_REDIRECT_TIMEOUT_MS)
        return self._url_path(self.page.url) == self._url_path(url)

    # ------------------------------------------------------------------
    # Chat deletion
    # ------------------------------------------------------------------

    async def _wait_link_gone(self, selector: str, chat_id: str, tries: int = 40) -> None:
        """
        Inputs: selector (str) - the deleted chat's sidebar link; chat_id (str) - for
        the log; tries (int) - checks 0.5 s apart.
        Output: None once no element matches selector (the chat left the sidebar).
        Raises RuntimeError when it is still there after the last check.
        """
        for _ in range(tries):
            try:
                if await self.page.locator(selector).count() == 0:
                    print(f"[{self._tag()}] Successfully deleted conversation {chat_id}.")
                    return
            except Exception:
                pass
            await asyncio.sleep(0.5)
        raise RuntimeError(
            "Deletion was requested, but the conversation could not be "
            f"verified as removed from the sidebar: {chat_id}")

    # After a successful delete, delete_current_chat opens the chat's old URL again
    # to check it really is gone (verify_chat_deleted), for every LLM. False = trust
    # the provider's delete without checking (set on the class or on one bot).
    VERIFY_DELETE = True

    async def verify_chat_deleted(self, url: str) -> bool | None:
        """
        Inputs: url (str) - the URL the deleted chat had.
        Output: bool | None - True when the chat can no longer be resumed: opening
        the URL redirects to another path within CHECK_REDIRECT_TIMEOUT_MS, or the
        page keeps the address but shows no message turn within HISTORY_WAIT_SEC
        (the same test a resume uses: _really_resumed); False when it still opens
        with its messages (the delete did not work); None when it cannot be told
        (the URL could not be opened, or the site did not redirect and the session
        has no message selector, _history_selector). Every outcome is printed as a
        "[Pipeline] Delete check:" line. Afterwards a new chat is opened
        (_open_new_chat), so the session is never left on the old chat. Never raises.
        """
        result = None
        try:
            self.ensure_running()
            print(f"[Pipeline] Delete check: opening the old chat URL {url}")
            if not await self._goto_and_check(url):
                print(f"[Pipeline] Delete check: OK - the old URL redirects to "
                      f"{self.page.url}, so the chat is gone.")
                result = True
            elif self._history_selector() is None:
                print("[Pipeline] Delete check: UNKNOWN - the old URL still opens and "
                      f"{self.__class__.__name__} has no message selector "
                      "(HISTORY_SELECTOR) to tell an empty page from the chat.")
            elif await self._chat_has_history():
                print("[Pipeline] Delete check: FAILED - the old URL still opens WITH "
                      "its messages, so the chat was NOT deleted.")
                result = False
            else:
                print(f"[Pipeline] Delete check: OK - the old URL opens but shows no "
                      f"messages after {self.HISTORY_WAIT_SEC}s, so the chat is gone.")
                result = True
        except Exception as e:
            print(f"[Pipeline] Delete check: UNKNOWN - could not open {url}: {e}")
        await self._open_new_chat()
        return result

    def _record_delete(self, status: dict) -> None:
        """
        Inputs: status (dict) - {"url", "deleted", "verified", "error", "at"} of the
        delete just tried.
        Output: None. Keeps it in self.delete_status, writes it into
        <session>/session_meta.json as "chat_delete" and prints one summary line
        ("[Pipeline] Chat delete result: ..."). Never raises.
        """
        self.delete_status = status
        self._write_session_meta()
        check = {True: "checked - the old URL no longer opens the chat",
                 False: "checked - the old URL STILL opens the chat",
                 None: "not checked"}[status.get("verified")]
        state = "deleted" if status.get("deleted") else "NOT deleted"
        line = f"[Pipeline] Chat delete result: {state} ({check})"
        if status.get("error"):
            line += f" - {status['error']}"
        print(line)

    # ------------------------------------------------------------------
    # Chat URLs of this run (a full chat is replaced by a new one)
    # ------------------------------------------------------------------
    def remember_chat_url(self, url: str | None, write: bool = True) -> None:
        """
        Inputs: url (str | None) - a URL the session's chat is (now) at; write (bool) -
        rewrite <session>/session_meta.json at once.
        Output: None. Adds url to self.chat_urls (oldest first; a URL whose path is
        already there is not added again) when it is a chat URL (is_chat_url).
        Never raises.
        """
        try:
            path = self._url_path(url)
            known = {self._url_path(u) for u in self.chat_urls}
            if self.is_chat_url(url) and path not in known:
                self.chat_urls.append(url)
                print(f"[Session] Chat URL recorded ({len(self.chat_urls)}): {url}")
                if write:
                    self._write_session_meta()
        except Exception as e:
            print(f"[Session] Could not record the chat URL: {e}")

    async def _prepare_page_for_delete(self) -> None:
        """
        Inputs: none.
        Output: None. Hook run before each chat is deleted (delete_current_chat), so a
        page left frozen or half-way by an error can still be used. Base: nothing;
        ChatGPT recovers a frozen tab. Must not raise.
        """

    async def _delete_one_chat(self, url: str | None) -> dict:
        """
        Inputs: url (str | None) - the chat to delete (None: the chat open now).
        Output: dict - {"url", "deleted", "verified", "error"} for it. Opens url
        first when the page is not on it; a chat URL that redirects elsewhere is
        already gone and counts as deleted (verified). Then deletes the open chat
        with delete_current_chat_from_recents and, with VERIFY_DELETE, checks the old
        URL no longer opens it (verify_chat_deleted). Never raises.
        """
        status = {"url": url, "deleted": False, "verified": None, "error": None}
        try:
            self.ensure_running()
            await self._prepare_page_for_delete()
            if url and self._url_path(self.page.url) != self._url_path(url):
                print(f"[Pipeline] Opening {url} to delete it...")
                if not await self._goto_and_check(url):
                    print(f"[Pipeline] {url} redirects to {self.page.url}: that chat is "
                          "already gone.")
                    status.update(deleted=True, verified=True)
                    return status
            print(f"[Pipeline] Deleting the conversation {url or self.page.url} from Recents...")
            await self.delete_current_chat_from_recents()
            print("[Pipeline] Conversation deleted from Recents.")
        except Exception as e:
            print(f"[Pipeline] Could not delete the conversation {url or ''} from Recents: {e}")
            status["error"] = str(e) or e.__class__.__name__
            return status

        status["deleted"] = True
        if self.VERIFY_DELETE and url and urlparse(url).path.strip("/"):
            status["verified"] = await self.verify_chat_deleted(url)
        if status["verified"] is False:
            status["deleted"] = False
            status["error"] = ("the delete reported success, but the old chat URL "
                               "still opens with its messages")
        return status

    async def delete_current_chat(self) -> bool:
        """
        Inputs: none.
        Output: bool - True if every chat of this run was deleted, False if any
        deletion failed. The chats are self.chat_urls (every chat URL the run used:
        a chat that was full and replaced by a new one is there too) plus the chat
        open now; the open one is deleted first, then the others, oldest first, each
        opened by its URL (_delete_one_chat) - so a delete still works when an error
        left the page on another URL. A failure on one chat does not stop the rest.
        The result is printed ("[Pipeline] Chat delete result:") and written into
        <session>/session_meta.json as "chat_delete" (url = the chat open at the start,
        deleted / verified for all of them together - verified: true / false / null
        = not checked - error, at, and "chats": one entry per chat). Only when every
        chat was deleted is the chat's local record folder log/<chat title>/ removed
        (_delete_chat_record), so the next run starts a new chat at once; otherwise
        it is kept, so the chat can still be resumed. Never raises, so it is safe in
        a `finally` block and won't hide the original exception.
        """
        current = None
        try:
            if self.page is not None and not self.page.is_closed():
                current = self.page.url
        except Exception:
            pass
        urls: list[str | None] = []
        if current and self.is_chat_url(current):
            urls.append(current)
        seen = {self._url_path(u) for u in urls}
        for u in self.chat_urls:                # the same chat once, by its path
            if self._url_path(u) not in seen:
                seen.add(self._url_path(u))
                urls.append(u)
        if not urls:
            urls = [None]                      # no chat URL known: try the open page

        if len(urls) > 1:
            print(f"[Pipeline] Deleting {len(urls)} chats of this run.")
        results = [await self._delete_one_chat(u) for u in urls]

        verified = [r["verified"] for r in results]
        status = {
            "url": current,
            "deleted": all(r["deleted"] for r in results),
            "verified": (False if False in verified else None if None in verified
                         else True),
            "error": "; ".join(f"{r['url'] or 'open chat'}: {r['error']}"
                               for r in results if r["error"]) or None,
            "at": datetime.now().isoformat(timespec="seconds"),
            "chats": results,
        }
        self._record_delete(status)
        if not status["deleted"]:
            return False
        self._delete_chat_record()
        return True

    # Keys of the title's meta.json that point at the chat on the site (the resume
    # token): dropped once that chat is deleted, so it is never resumed by mistake.
    TOKEN_KEYS = ("urlid", "urlids", "round_idx", "last_task_text", "last_task_urlid")

    def _delete_chat_record(self) -> None:
        """
        Inputs: none.
        Output: None. The chat was deleted on the site: removes the resume token from
        log/<chat title>/meta.json (TOKEN_KEYS and _token_extra()'s keys; the rest of
        the file and every log of the title are kept - the title folder is only ever
        deleted as a whole, from the GUI). Skipped when there is no chat title or no
        token. Errors are printed, never raised.
        """
        path = self._token_path()
        if path is None or not path.is_file():
            return
        try:
            meta = self._read_token()
            keys = [*self.TOKEN_KEYS, *self._token_extra()]
            if not any(k in meta for k in keys):
                return
            for key in keys:
                meta.pop(key, None)
            self._atomic_write_json(path, meta)
            print(f"[Pipeline] Removed the deleted chat's resume token from {path}.")
        except Exception as e:
            print(f"[Pipeline] Could not update {path}: {e}")

    # ------------------------------------------------------------------
    # Session
    # ------------------------------------------------------------------
    # Matches the message turns of an open chat (set per session; None = TURN_SELECTOR
    # if the session has one, else no check). A saved chat whose page shows none of
    # them did not really open: the site kept the chat's address but shows "not
    # found" or an empty page instead of redirecting, so it is treated as gone.
    HISTORY_SELECTOR: str | None = None
    HISTORY_WAIT_SEC = 15     # how long an opened chat may take to show its first turn

    def _history_selector(self) -> str | None:
        """
        Inputs: none.
        Output: str | None - HISTORY_SELECTOR, else the session's TURN_SELECTOR (a
        str, e.g. DeepSeek's), else None (no check).
        """
        sel = self.HISTORY_SELECTOR or getattr(self, "TURN_SELECTOR", None)
        return sel if isinstance(sel, str) and sel else None

    async def _chat_has_history(self) -> bool:
        """
        Inputs: none.
        Output: bool - True when the open chat shows at least one message turn within
        HISTORY_WAIT_SEC (or the session has no selector to check with); False for a
        page that kept a saved chat's address but holds no messages.
        """
        sel = self._history_selector()
        if not sel:
            return True
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.HISTORY_WAIT_SEC
        while True:
            try:
                if await self.page.locator(sel).count():
                    return True
            except Exception:
                pass
            if loop.time() > deadline:
                return False
            await asyncio.sleep(0.5)

    async def _open_new_chat(self) -> None:
        """
        Inputs: none.
        Output: None. Opens the site's new-chat page (NEW_CHAT_URL, else BASE_URL) and
        waits for its composer, so a chat that turned out to be gone is left behind
        before the agent prompt is sent. Problems are printed, never raised.
        """
        url = getattr(self, "NEW_CHAT_URL", None) or self.BASE_URL
        if not url:
            return
        try:
            print(f"[Session] Opening a new chat: {url}")
            await self.page.goto(url, wait_until="domcontentloaded")
            await self.page.wait_for_timeout(1500)
            await self.get_composer()
        except Exception as e:
            print(f"[Session] Could not open a new chat ({e}); using the current page.")

    async def _really_resumed(self, how: str) -> bool:
        """
        Inputs: how (str) - which resume this was, for the log ("saved chat", "URL").
        Output: bool - True when the opened chat shows its messages (_chat_has_history);
        otherwise prints why, opens a new chat (_open_new_chat) and returns False, so
        the caller sends the agent prompt to that new chat.
        """
        if await self._chat_has_history():
            return True
        print(f"[Session] The {how} opened at {self.page.url} but shows no messages "
              f"after {self.HISTORY_WAIT_SEC}s (deleted or not found): starting a new "
              "chat and sending the agent prompt.")
        await self._open_new_chat()
        return False

    async def _resume_from_url(self, url: str) -> bool:
        """
        Inputs: url (str) - full URL of an existing chat.
        Output: bool - True if the page ended up on that chat's path and the
        composer is usable; False otherwise (never raises).
        """
        self.ensure_running()
        try:
            print(f"[Session] Resuming chat from URL: {url}")
            if not await self._goto_and_check(url):   # redirected away: chat is gone
                print(f"[Session] Redirected to {self.page.url}; URL not usable.")
                return False
            await self.get_composer()
            return True
        except Exception as e:
            print(f"[Session] Could not resume from URL ({e}).")
            return False

    async def initialize(self, resume_url: str | None = None):
        """
        Inputs: resume_url (str|None) - URL of an existing chat to continue.
        Output: None. Starts the provider session once (idempotent). Resume
        order: resume_url, then the saved chat of chat_title. A resume only counts
        when the opened chat shows its messages (_really_resumed): a site that keeps
        a deleted chat's address without redirecting is caught there, and a new
        chat is opened instead. If either resumes, the agent skill prompt is NOT
        sent (the chat already has it); otherwise the skill prompt is sent to a
        fresh chat (send_agent_skill: no protocol is applied to that round's reply).
        With self.resume_required, a resume_url that cannot be resumed raises
        RuntimeError instead of falling back.
        """
        if self.initialized:
            return

        if self.agent_skill is None:
            self.agent_skill = self.default_agent_skill()

        await self._initialize_provider()
        await self._install_pause_hotkeys()

        resumed = False
        if resume_url:
            resumed = await self._resume_from_url(resume_url)
            if resumed:
                resumed = await self._really_resumed("chat URL")
            if resumed and self.chat_title:
                await self._save_chat_token(self.chat_title)
            elif not resumed:
                if self.resume_required:
                    raise RuntimeError(f"Could not resume the chat at {resume_url}")
                print("[Session] Falling back to a new chat.")

        if not resumed and self.chat_title:
            resumed = await self._resume_chat(self.chat_title)
            if resumed:
                resumed = await self._really_resumed("saved chat")

        self.resumed = resumed
        if resumed:            # same chat as an earlier session: it already holds those files
            self._adopt_file_history()

        if not resumed and self.agent_skill:
            await self.send_agent_skill(self.agent_skill)
            if self.chat_title:
                await self._save_chat_token(self.chat_title)

        self.initialized = True

    def _adopt_file_history(self) -> None:
        """
        Inputs: none (uses the page's current chat URL).
        Output: None. After a chat is resumed, takes over the file history of EVERY
        earlier session of the same chat (_earlier_sessions: the chat's address is the
        session's "url" or one of its "chat_urls"), so the files sent there count as
        sent here and every version they kept can be asked for ([version: N]) and
        restored. The newest session is taken over whole (FileHistory.adopt: statuses,
        send records, resume baseline, task); each older one only adds the versions
        the history does not hold yet (_merge_older_history), so one session with a
        broken or empty history no longer cuts off the ones before it. Never raises.
        """
        sessions = self._earlier_sessions()
        if not sessions:
            return
        history = self.file_history
        for i, (folder, _meta) in enumerate(sessions):
            try:
                if i == 0:
                    if history.adopt(folder):
                        print(f"[Session] File history taken over from {folder}")
                    continue
                added = self._merge_older_history(folder)
                if added:
                    print(f"[Session] {added} older file version(s) taken over from {folder}")
            except Exception as e:
                print(f"[Session] Could not take over the file history of {folder}: {e}")

    def _merge_older_history(self, folder: Path) -> int:
        """
        Inputs: folder (Path) - the log folder of an OLDER session of this chat.
        Output: int - how many file versions were added. Every version it kept whose
        content this session's history does not hold yet is put before the versions
        already there (it is older), the versions of that file are numbered again
        from 0, and its content copy is copied in (file_history/blobs/). Statuses,
        send records, the baseline and the task are not touched (the newest session's
        win). Raises what reading the folder raises.
        """
        history = self.file_history
        other = FileHistory(folder)
        added = 0
        for path, rec in other.files.items():
            mine = history.files.setdefault(path, {"asked": False, "versions": []})
            have = {v.get("hash") for v in mine.get("versions", [])}
            older = []
            for v in rec.get("versions", []):
                digest = v.get("hash")
                if not digest or digest in have:
                    continue
                have.add(digest)
                src, dst = other._blob(digest), history._blob(digest)
                if src.is_file() and not dst.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                older.append({**v, "session": folder.name})
            if not older:
                continue
            mine["versions"] = older + list(mine.get("versions", []))
            for n, v in enumerate(mine["versions"]):
                v["version"] = n
            mine["asked"] = bool(mine.get("asked") or rec.get("asked"))
            added += len(older)
        if added:
            history.save()
        return added

    def _earlier_sessions(self) -> list[tuple[Path, dict]]:
        """
        Inputs: none (uses the page's current chat URL).
        Output: list[(folder, meta)] - every earlier session of the chat open now,
        newest first (by chat_start_time): log/*/*/session_meta.json (the session
        folders of every chat title) whose "url" or any entry of
        "chat_urls" has the same URL path (a ChatGPT chat that became too long moves
        to a new address, so a session's last "url" is not the only chat it used);
        this session left out. [] when there is none or no page. Never raises.
        """
        try:
            here = self._url_path(self.page.url)
        except Exception:
            return []
        if not here:
            return []
        found: list[tuple[str, Path, dict]] = []
        for meta_path in self.log_root.glob(f"*/*/{self.SESSION_META_NAME}"):
            try:
                if meta_path.parent.resolve() == self.session_dir.resolve():
                    continue
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(meta, dict):
                continue
            urls = [meta.get("url"), *(meta.get("chat_urls") or [])]
            if here not in {self._url_path(u) for u in urls if isinstance(u, str)}:
                continue
            started = str(meta.get("chat_start_time") or meta_path.parent.name)
            found.append((started, meta_path.parent, meta))
        found.sort(key=lambda t: t[0], reverse=True)
        return [(folder, meta) for _, folder, meta in found]

    def _earlier_session_meta(self) -> tuple[Path, dict] | None:
        """
        Inputs: none (uses the page's current chat URL).
        Output: (folder, meta) | None - the newest earlier session of the chat open now
        (_earlier_sessions: same address as its "url" or one of its "chat_urls"); None
        when there is none or no page. Never raises.
        """
        sessions = self._earlier_sessions()
        return sessions[0] if sessions else None

    def previous_task_text(self) -> str | None:
        """
        Inputs: none (uses the page's current chat URL).
        Output: str|None - the task text the chat open now was last given in an
        earlier session: "last_task_text" of the newest earlier session of this chat
        (log/*/*/session_meta.json, same URL), else that of the resume token
        log/<chat title>/meta.json when its "last_task_urlid" is this chat; None when
        neither has one (a new chat, or a chat started before last_task_text was kept).
        Never raises.
        """
        try:
            found = self._earlier_session_meta()
            text = found[1].get("last_task_text") if found is not None else None
            if not (isinstance(text, str) and text.strip()) and self.chat_title:
                token = self._read_token()
                urlid = self.chat_id_from_url(self.page.url) if self.page else None
                if urlid and isinstance(token, dict) and token.get("last_task_urlid") == urlid:
                    text = token.get("last_task_text")
        except Exception as e:
            print(f"[Session] Could not read the chat's last task: {e}")
            return None
        return text.strip() if isinstance(text, str) and text.strip() else None

    def remember_task_text(self, task: str | None) -> None:
        """
        Inputs: task (str|None) - the task text the chat has just been given.
        Output: None. Kept as self.last_task_text and written to session_meta.json
        ("last_task_text") and, when this chat is the one the resume token
        log/<chat title>/meta.json names (other keys kept), to the token as
        "last_task_text" + "last_task_urlid", so a later resume of this chat sees a
        changed task (previous_task_text). Never raises.
        """
        text = (task or "").strip() or None
        self.last_task_text = text
        self._write_session_meta()
        if not text or not self.chat_title:
            return
        try:
            if not self.page or self.page.is_closed():
                return
            urlid = self.chat_id_from_url(self.page.url)
            token = self._read_token()
            if not urlid or not token:
                return
            urlids = [u for u in (token.get("urlids") or []) if u] or [token.get("urlid")]
            if urlid not in urlids:
                return
            token["last_task_text"] = text
            token["last_task_urlid"] = urlid
            self._atomic_write_json(self._token_path(), token)
        except Exception as e:
            print(f"[Session] Could not save the chat's task in the resume token: {e}")

    async def send_agent_skill(self, skill: str) -> str:
        """
        Inputs: skill (str) - the protocol prompt to install in the chat.
        Output: str - the raw reply. It is only logged (history.jsonl): no
        protocol is applied to it - no extra-file request, external action,
        task checklist, code window or finish signal is read from it.
        Sends the skill followed by SKILL_SETUP_NOTE, so the LLM answers with a
        short acknowledgement instead of starting work, then waits until it is
        done. bot.agent_skill is left unchanged.
        """
        reply = await self.send_capped(
            skill.rstrip() + "\n\n" + self.QUEUE_PROTOCOL_DOC + "\n\n" + SKILL_SETUP_NOTE)
        await self._wait_for_agent_done()
        return reply

    def default_agent_skill(self) -> str:
        """Inputs: none. Output: str - default instructions given to the LLM."""
        return BASE_AGENT_PROMPT

    # ------------------------------------------------------------------
    # File upload / extra-file requests
    # ------------------------------------------------------------------

    async def _attach_files(self, paths: list[Path]) -> None:
        """
        Inputs: paths (list[Path]) - local files to attach to the next prompt.
        Output: None. Sets the files on the page's hidden <input type=file>;
        subclasses may override. Raises on failure.
        """
        self.ensure_running()

        file_input = self.page.locator("input[type='file']").first
        await file_input.wait_for(state="attached", timeout=5000)
        await file_input.set_input_files([str(p) for p in paths])
        await asyncio.sleep(2)

    # Max characters of one file-answer message (ChatGPT's composer takes ~25k).
    # Files that do not fit wait for the next request; a single text file
    # bigger than this on its own is split (SPLIT_LARGE_FILES) or attached.
    INLINE_MAX_CHARS = COMPOSER_MAX_CHARS   # one file-answer message = the composer cap

    # Split a single text file longer than the composer cap (COMPOSER_MAX_CHARS)
    # into parts, cut only at line ends (never inside a line), one message per
    # part, instead of attaching it. Set either on the class or on one bot
    # (bot.SPLIT_LARGE_FILES = False) to change it. A file too big for one message
    # is attached when this is off. Each part holds at most min(COMPOSER_MAX_CHARS,
    # message budget) - PART_HEAD_ROOM characters, except a single line longer than
    # that, which goes alone in its own part, uncut.
    SPLIT_LARGE_FILES = True

    PARTIAL_FILES_NOTE = (
        "This is some of the files needed (one message holds at most {limit} "
        "characters). If it is not enough, ask for the other files still needed, "
        "one per line: ### I need: file content: <path>\n"
        "Not sent yet: {names}"
    )

    # Sent with every part but the last of a text file too big for one message
    # (or longer than the composer cap): the parts go out back to back, their
    # replies ignored.
    PART_NOTE = "(Part {i} of {n} of `{name}`: the file continues in the next message.)"
    PART_LAST_NOTE = "(Part {n} of {n} of `{name}`: the file is complete.)"
    PART_WAIT_NOTE = ("More follows in the next message - do not answer yet: reply with one "
                      "window holding only the line " + WAIT_SIGNAL)
    PART_HEAD_ROOM = 400      # chars kept free in a part message for its header and note
    # Sent with every file message but the last when the files asked for need
    # more than one message (each message holds at most INLINE_MAX_CHARS).
    MORE_FILES_NOTE = ("More of the files you asked for follow in the next message - do "
                       "not answer yet: reply with one window holding only the line "
                       + WAIT_SIGNAL)
    # Short protocol reminders sent when the reply to such a message is not the wait
    # signal, before the next message goes out (send_waiting).
    WAIT_RETRIES = 2

    # Set by the running pipeline (PipelineAgent._ask_apply): callable(reply) -> list of
    # files written. A reply to a message that said more follows (send_waiting) that
    # holds code windows anyway is APPLIED with it at once, so nothing the LLM sends in
    # the middle of a file transfer is lost, and the next file message (read from disk
    # only then) already holds the change. None = such replies are not applied.
    part_reply_handler = None
    PART_APPLIED_NOTE = (
        "The changes in your last reply WERE applied ({files}) and the files I send next "
        "already hold them; but more of what you asked for follows, so for now reply "
        "only with the wait line."
    )
    PART_APPLY_FAILED_NOTE = ("(Some parts of it could not be applied; you will get the "
                              "list with my last message.)")

    def _apply_part_reply(self, reply: str) -> str:
        """
        Inputs: reply (str) - the LLM's answer to a message that said more follows.
        Output: str - a note for the reminder: which files its code windows changed
        (part_reply_handler applied them), or "" when it held no code window, nothing
        was applied, or no handler is set. Errors are printed, never raised.
        """
        handler = self.part_reply_handler
        if handler is None or not (self.ANY_HEADER_RE.search(reply or "")
                                   or "### This is a file" in (reply or "")
                                   or "### This is a folder" in (reply or "")
                                   or "### This is a new img" in (reply or "")):
            return ""
        try:
            print("[Upload] The reply to a part message holds code windows; applying them "
                  "now.")
            written = list(handler(reply) or [])
        except Exception as e:
            print(f"[Upload] Could not apply the code windows of that reply: {e}")
            return ""
        if not written:
            return self.PART_APPLY_FAILED_NOTE
        names = ", ".join(f"`{Path(p).name}`" for p in written[:8])
        return self.PART_APPLIED_NOTE.format(files=names)

    async def send_waiting(self, text: str) -> str:
        """
        Inputs: text (str) - a message that ends with PART_WAIT_NOTE or MORE_FILES_NOTE
        (more of the same answer follows).
        Output: str - the LLM's reply. Sends text. A reply that holds code windows
        anyway is applied at once (_apply_part_reply, through part_reply_handler), so
        those changes are never lost. While the reply is not the wait signal
        (is_wait_signal), sends the short protocol reminder (reminder_prompt; it says
        when the changes were applied) up to WAIT_RETRIES times, so the next part goes
        out only after a good reply (after the last try it goes out anyway, with a log
        line). Sets self._waiting_used, so upload_local_files ends its last message
        with LAST_PART_NOTE.
        """
        self._waiting_used = True
        reply = await self.send_prompt(text)
        for n in range(1, self.WAIT_RETRIES + 1):
            applied = self._apply_part_reply(reply)
            if self.is_wait_signal(reply):
                return reply
            print(f"[Upload] The reply to a part message was not the wait signal; sending "
                  f"the short protocol reminder ({n}/{self.WAIT_RETRIES}).")
            reply = await self.send_prompt(reminder_prompt(
                "my last message said more follows in the next message, so the only "
                "valid reply was one window holding only the line " + WAIT_SIGNAL + "."
                + (" " + applied if applied else ""),
                "More follows after your reply: send only that line now."))
        self._apply_part_reply(reply)          # the last answer, if it holds code windows
        if not self.is_wait_signal(reply):
            print("[Upload] Still no wait signal; sending the next part anyway.")
        return reply

    async def send_capped(self, text: str, final_note: str = "") -> str:
        """
        Inputs: text (str) - a whole message to send; final_note (str) - extra text
        appended to the LAST part only.
        Output: str - the LLM's reply to the last message. A message of at most
        COMPOSER_MAX_CHARS is sent in one go (send_prompt); a longer one is cut into
        whole-line parts of at most COMPOSER_MAX_CHARS (split_text), each sent as its
        own message - every part but the last ends with PART_WAIT_NOTE (send_waiting,
        which waits for the wait signal), the last with LAST_PART_NOTE - so no single
        message ever exceeds the composer cap. The length counted is the whole message,
        not only file content.
        """
        if final_note:
            text = text.rstrip("\n") + "\n\n" + final_note
        if len(text) <= self.COMPOSER_MAX_CHARS:
            return await self.send_prompt(text)
        size = max(self.COMPOSER_MAX_CHARS - self.PART_HEAD_ROOM, 1000)
        parts = self.split_text(text, size)
        n = len(parts)
        print(f"[Upload] A message of {len(text)} chars is over the composer cap "
              f"({self.COMPOSER_MAX_CHARS}); sending it in {n} part(s).")
        self._capping = True
        try:
            for i, part in enumerate(parts[:-1], 1):
                await self.send_waiting(f"(Message part {i}/{n}: more follows.)\n"
                                        + part.rstrip("\n") + "\n\n" + self.PART_WAIT_NOTE)
            last = (f"(Message part {n}/{n}: the last part.)\n" + parts[-1].rstrip("\n")
                    + "\n\n" + LAST_PART_NOTE)
            return await self.send_prompt(last)
        finally:
            self._capping = False

    # ------------------------------------------------------------------
    # The file queue (what the LLM asked for; persistent in the send records) and
    # dropping files from it (### no need)
    # ------------------------------------------------------------------
    QUEUE_STATUS_HEADER = "### Files still in the queue (what you asked for):"
    QUEUE_REMINDER = (
        "Some files or parts you asked for are not all sent yet (see the queue above). "
        "You never need to re-ask for a file marked done or partly - it is sent or on "
        "its way. To drop something you no longer need so I do not send it, put ONE line "
        "per item in your reply (same format as ### I need): ### no need: <path>  (whole "
        "file) or ### no need: <path>: [kind, name][kind, name]  (only those parts)."
    )
    # Documentation of the queue and of ### no need, appended to the agent skill
    # (install_agent_skill), so every chat is told about them.
    QUEUE_PROTOCOL_DOC = (
        "FILE QUEUE AND DROPPING FILES\n"
        "the files and parts you ask for with ### I need go into a queue. When I send "
        "files and some you asked for are still not all sent, I add a short list at the "
        "end, each file marked done / partly / unsent, with a reminder. You never need to "
        "re-ask for a file marked done or partly: it is sent or on its way.\n"
        "if you decide you no longer need a file or part still in the queue, drop it so I "
        "do not send it: put in your reply ONE line per item, the same format as "
        "### I need:\n"
        "### no need: path/to/file.py\n"
        "### no need: path/to/file.py: [class, Parser][function, run], [function, helper]\n"
        "a line with no brackets drops the whole file; with brackets it drops only those "
        "parts (titles copied from the file hierarchy, exactly as for ### I need). "
        "Dropping something already sent does nothing. ### no need lines may be in the "
        "same reply as code windows or ### I need lines.\n"
    )

    def _queue_entries(self):
        """
        Inputs: none.
        Output: list[tuple[str, str]] - (path, status) for every file the LLM asked for
        at least once, status "done" (sent, nothing still waiting), "partly" (some sent,
        some waiting) or "unsent" (asked, nothing sent), read from the persistent send
        records (file_history). [] when there is no history. Never raises.
        """
        history = getattr(self, "file_history", None)
        if history is None:
            return []
        out = []
        try:
            for key, rec in (history.files or {}).items():
                send = rec.get("send")
                if not send:
                    continue
                states = [(send.get("hierarchy") or {}).get("state")]
                states += [p.get("state") for p in (send.get("parts") or {}).values()]
                asked = any(st == self.SEND_ASKED for st in states)
                sent = any(st == self.SEND_SENT for st in states)
                if not (asked or sent):
                    continue
                out.append((key, "partly" if (asked and sent)
                            else ("unsent" if asked else "done")))
        except Exception as e:
            print(f"[Upload] Could not read the file queue: {e}")
            return []
        return out

    def _queue_status_block(self):
        """
        Inputs: none.
        Output: (block, pending) - a text block listing the queue (unsent / partly /
        done files) and whether anything is still waiting to be sent. block is "" when
        the queue is empty.
        """
        entries = self._queue_entries()
        if not entries:
            return "", False
        pending = any(st in ("unsent", "partly") for _, st in entries)
        order = {"unsent": 0, "partly": 1, "done": 2}
        entries.sort(key=lambda e: (order.get(e[1], 3), e[0]))
        return ("\n".join([self.QUEUE_STATUS_HEADER]
                           + [f"- {name}: {st}" for name, st in entries]), pending)

    NO_NEED_RE = re.compile(r"^[ \t]*###[ \t]*no[ \t]*need[ \t]*:[ \t]*(.+?)[ \t]*$",
                            re.IGNORECASE | re.MULTILINE)

    def parse_no_need(self, text: str) -> dict:
        """
        Inputs: text (str) - an LLM reply.
        Output: dict {name: [titles, ...]} - the files / parts the LLM said it no longer
        needs, read from "### no need: <path>" / "### no need: <path>: [kind, name]..."
        lines (same bracket format as ### I need: file content). {} when there is none.
        Each line is rewritten as a file-content request and parsed by
        parse_extra_file_request, so the grammar is exactly the request one. Never raises.
        """
        specs = []
        for m in self.NO_NEED_RE.finditer(text or ""):
            spec = m.group(1).strip()
            low = spec.lower()
            for pre in ("file content:", "file:", "content:"):
                if low.startswith(pre):
                    spec = spec[len(pre):].strip()
                    break
            if spec:
                specs.append("### I need: file content: " + spec)
        if not specs:
            return {}
        try:
            return self.parse_extra_file_request("\n".join(specs)) or {}
        except Exception as e:
            print(f"[Upload] Could not parse a '### no need' request: {e}")
            return {}

    def apply_no_need(self, reply: str, search_root="."):
        """
        Inputs: reply (str) - an LLM reply; search_root (str|Path) - where the named
        files are looked up.
        Output: list[str] - the files whose QUEUED (asked, not yet sent) hierarchy or
        parts were dropped from the queue (set back to SEND_UNASKED), so they are not
        sent and no longer count as pending. Already-sent parts are left untouched; a
        line with no brackets drops the whole file. Never raises.
        """
        reqs = self.parse_no_need(reply)
        history = getattr(self, "file_history", None)
        if not reqs or history is None:
            return []
        try:
            found, _ = self.search_local_files(reqs, search_root)
        except Exception as e:
            print(f"[Upload] '### no need' lookup failed: {e}")
            return []
        dropped = []
        for name, path in found.items():
            try:
                path = Path(path)
                send = self._send_rec(path)
                if send is None:
                    continue
                asked = reqs.get(name, [])
                hit = False

                def drop_hier():
                    h = send.get("hierarchy") or {}
                    if h.get("state") == self.SEND_ASKED:
                        h["state"] = self.SEND_UNASKED
                        return True
                    return False

                if not asked:                  # whole file: drop everything queued
                    hit = drop_hier() or hit
                    for part in (send.get("parts") or {}).values():
                        if part.get("state") == self.SEND_ASKED:
                            part["state"] = self.SEND_UNASKED
                            hit = True
                    rec = history.files.get(history.key(path))
                    if rec and hit:
                        rec["asked"] = False
                else:
                    for titles in asked:
                        if titles in (["hierarchy"], [file_outline.HIERARCHY]):
                            hit = drop_hier() or hit
                            continue
                        part = (send.get("parts") or {}).get(self._part_key(titles))
                        if part and part.get("state") == self.SEND_ASKED:
                            part["state"] = self.SEND_UNASKED
                            hit = True
                if hit:
                    dropped.append(name)
            except Exception as e:
                print(f"[Upload] '### no need' on {name} failed: {e}")
        if dropped:
            try:
                history.save()
            except Exception:
                pass
            print(f"[Upload] Dropped from the queue (### no need): {dropped}")
        return dropped

    @staticmethod
    def _empty_file_block(name: str) -> str:
        """
        Inputs: name (str) - the file's path as asked.
        Output: str - the block pasted for a file that exists but is empty: it tells
        the LLM to write the whole file with a modified-code window.
        """
        return (f"\n### This is my file content: {name}\n"
                "[THIS FILE EXISTS BUT IS EMPTY (0 characters of content). "
                "There is nothing to patch: write its full content with "
                f"'### This is a modified code:{name}' (no %%% part).]")

    @staticmethod
    def split_text(text: str, size: int) -> list[str]:
        """
        Inputs: text (str) - file content; size (int) - most characters per part (> 0).
        Output: list[str] - consecutive parts that join back to text exactly, each
        made of whole lines only (cut at line ends, never inside a line). A part
        holds as many lines as fit in size; a single line longer than size becomes
        a part on its own, uncut (so that part is longer than size).
        """
        parts, cur = [], ""
        for line in text.splitlines(keepends=True):
            if cur and len(cur) + len(line) > size:
                parts.append(cur)
                cur = ""
            cur += line
        if cur or not parts:
            parts.append(cur)
        return parts

    def _should_split(self, text: str) -> bool:
        """
        Inputs: text (str) - a whole file's content.
        Output: bool - True when SPLIT_LARGE_FILES is on and the file is longer than
        the composer cap (COMPOSER_MAX_CHARS), so it goes in line-cut parts instead
        of whole.
        """
        return bool(self.SPLIT_LARGE_FILES) and len(text) > self.COMPOSER_MAX_CHARS

    def _split_part_size(self, budget: int) -> int:
        """
        Inputs: budget (int) - characters one file message may hold.
        Output: int - most content characters per part: the smaller of
        COMPOSER_MAX_CHARS and budget, minus PART_HEAD_ROOM (at least 1000).
        """
        return max(min(self.COMPOSER_MAX_CHARS, budget) - self.PART_HEAD_ROOM, 1000)

    async def _send_file_parts(self, name: str, text: str, size: int) -> str:
        """
        Inputs: name (str) - the file's path as asked; text (str) - its content;
        size (int) - most content characters per part.
        Output: str - the LAST part's block ("### Content of `name` (part n/n,
        lines a-b):" + content + PART_LAST_NOTE), to send with the main file
        message. The text is cut only at line ends (split_text). Every earlier
        part is sent here as its own message with PART_NOTE and PART_WAIT_NOTE;
        the LLM's replies to those are ignored. A part made of one line longer
        than size is sent whole and a warning is printed.
        """
        parts = self.split_text(text, size)
        n = len(parts)
        print(f"[Upload] {name}: {len(text)} chars, {len(text.splitlines())} lines; "
              f"sending it in {n} part(s), cut at line ends.")
        heads, start = [], 1
        for i, chunk in enumerate(parts, 1):
            count = chunk.count("\n") + (0 if chunk.endswith("\n") or not chunk else 1)
            end = max(start + count - 1, start)
            heads.append(f"### This is my file content: {name} (part {i}/{n}, "
                         f"lines {start}-{end}):")
            if len(chunk) > size:
                print(f"[Upload] {name}: part {i} is one line of {len(chunk)} chars "
                      f"(over {size}); sent whole, not cut.")
            start = end + 1
        for i, chunk in enumerate(parts[:-1], 1):
            await self.send_waiting(
                f"{heads[i - 1]}\n{chunk}\n\n"
                + self.PART_NOTE.format(i=i, n=n, name=name) + "\n" + self.PART_WAIT_NOTE)
        return (f"\n{heads[-1]}\n{parts[-1]}\n"
                + self.PART_LAST_NOTE.format(n=n, name=name))

    # Files with a hierarchy (code, LaTeX, Markdown; see local/file_outline.py) always
    # come in two steps: a request for such a file first gets its hierarchy (whatever
    # its size, and even when it asked for [all] or for parts: FIRST_REQUEST_NOTE),
    # and only a later request gets the parts named ([kind, name] ...), or the whole
    # file ([all] / "file content"). The hierarchy is sent again first whenever it
    # changed since the LLM last saw it (a declaration added, removed or renamed),
    # so the LLM never asks for parts by titles that no longer exist. A later request
    # without brackets, or [hierarchy], gets the hierarchy again. Files without a
    # hierarchy (.txt, .json, config files, ...) always come whole.
    #
    # Send records (FileHistory.files[<path>]["send"], kept in
    # <session>/file_history/index.json, so a resumed chat keeps them):
    #   "hierarchy": {"state", "sig", "time"}  - the file's hierarchy
    #   "parts": {"<title path>": {"state", "sig", "time"}}  - each part, "[all]" = the
    #                                         whole file
    # state is SEND_UNASKED ("unasked": never sent, or changed since it was sent),
    # SEND_ASKED ("asked": asked for, waiting to go out) or SEND_SENT ("sent": in the
    # chat, as it is now). sig is
    # the hash of what was sent (the hierarchy's titles / the part's text), so a change
    # is seen even when it was made outside this chat. Every file the LLM can see starts
    # as unasked (register_send_files); a change by the LLM (note_files_changed) puts
    # what changed back to unasked, so a later request sends it anew. What is sent is
    # always read from disk at the moment its message is composed, so a part changed
    # while it waits as "asked" goes out in its newest version.
    HIERARCHY_FIRST = True
    # Data files only (_data_file_mode): a text table / JSON file asked for without
    # brackets gets its summary from this size on.
    HIERARCHY_MIN_CHARS = 6000
    HIERARCHY_NOTE = ""        # nothing is added under a file hierarchy (the prompt explains it)
    SEND_UNASKED, SEND_ASKED, SEND_SENT = "unasked", "asked", "sent"
    FIRST_REQUEST_NOTE = (
        "`{name}`: {why}, so you get its hierarchy first and what you asked for "
        "({asked}) was not sent yet. Ask again now: [kind, name] for the parts you "
        "need, or ### I need: file content: {name} for the whole file."
    )
    FIRST_REQUEST_WHY_NEW = "this is the first time you see this file"
    FIRST_REQUEST_WHY_CHANGED = "its hierarchy changed since you last saw it"
    PARTS_MISSING_NOTE = "Not found in `{name}`: {parts} - use the titles of its hierarchy below."
    # The same, for a part asked for before a resumed chat was left (send_pending_files):
    # it was there then, so it was removed or renamed meanwhile.
    RESUME_PARTS_MISSING_NOTE = (
        "Not found in `{name}`: {parts} - it does not exist in the file any more (it may "
        "have been deleted or renamed by hand while this chat was left). If you still need "
        "it, write it again yourself; the file's current hierarchy is below.")
    # An earlier version of a file (### I need: file content: <file>: [version: previous]
    # or [version: N]), answered from the file history.
    VERSION_WORD = "version"
    VERSION_NONE_NOTE = ("`{name}`: no earlier version of this file is kept in this chat's "
                         "history, only the current one.")
    VERSION_LIST_NOTE = ("Versions of `{name}` kept in this chat's history (oldest first; "
                         "ask with [version: N], or [version: previous] for the one "
                         "before the current content): {versions}")
    # Text after the file name of a request line that is not a [kind, name] part.
    REQUEST_PROSE_NOTE = (
        "The text after `{name}` in your request was ignored ({text!r}): a request line "
        "names the file and, optionally, [kind, name] parts. I always send a file as it "
        "is NOW. For an earlier version (e.g. from before a bad edit) ask with "
        "### I need: file content: {name}: [version: previous] (or [version: N])."
    )

    # ------------------------------------------------------------------
    # Send records (see above)
    # ------------------------------------------------------------------
    @staticmethod
    def _sig(text: str) -> str:
        """Inputs: text (str). Output: str - a short hash of it (what was sent)."""
        return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:16]

    @classmethod
    def _hierarchy_sig(cls, root: dict) -> str:
        """
        Inputs: root (dict) - a file_outline.build() tree.
        Output: str - a hash of its titles and their nesting (not of line numbers or
        sizes): it changes only when a declaration / section is added, removed,
        renamed or moved to another parent.
        """
        lines: list[str] = []

        def walk(node: dict, depth: int) -> None:
            """Inputs: node (dict), depth (int). Output: None; appends one line per child."""
            for child in node.get("children", []):
                lines.append(f"{depth}|{child.get('title')}")
                walk(child, depth + 1)

        walk(root, 0)
        return cls._sig("\n".join(lines))

    @staticmethod
    def _part_key(titles: list[str]) -> str:
        """Inputs: titles (list[str]) - one request path. Output: str - its record key."""
        if titles == ["all"]:
            return "[all]"
        if len(titles) == 1 and titles[0].strip("[] \t").lower() == file_outline.START:
            return file_outline.START_TITLE
        return "".join(titles)

    def _send_rec(self, path: Path) -> dict | None:
        """
        Inputs: path (Path) - a file.
        Output: dict | None - its send record (created when missing: hierarchy unasked,
        no parts), or None when the session has no file history.
        """
        history = getattr(self, "file_history", None)
        if history is None:
            return None
        rec = history.files.setdefault(history.key(path), {"asked": False, "versions": []})
        send = rec.setdefault("send", {})
        send.setdefault("hierarchy", {"state": self.SEND_UNASKED, "sig": None})
        send.setdefault("parts", {})
        return send

    def _set_send(self, path: Path, what: str, state: str, sig: str | None = None,
                  key: str | None = None, save: bool = True) -> None:
        """
        Inputs: path (Path); what (str) - "hierarchy" or "part"; state (str) - one of
        SEND_UNASKED / SEND_ASKED / SEND_SENT; sig (str|None) - what was sent (kept
        for SEND_SENT); key (str|None) - the part's record key (what = "part"); save
        (bool) - rewrite index.json now.
        Output: None. Updates the file's send record. Never raises.
        """
        try:
            send = self._send_rec(path)
            if send is None:
                return
            entry = (send["hierarchy"] if what == "hierarchy"
                     else send["parts"].setdefault(key or "[all]", {}))
            entry["state"] = state
            if state == self.SEND_SENT:
                entry["sig"] = sig
            entry["time"] = datetime.now().isoformat(timespec="seconds")
            if save:
                self.file_history.save()
        except Exception as e:
            print(f"[History] Could not update the send record of {Path(path).name}: {e}")

    def register_send_files(self, files) -> None:
        """
        Inputs: files (Iterable[Path]) - every file the LLM can see (the run's start).
        Output: None. Each gets a send record (hierarchy unasked) when it has none yet,
        so the record lists every file of the project. Never raises.
        """
        history = getattr(self, "file_history", None)
        if history is None:
            return
        try:
            for f in files:
                self._send_rec(Path(f))
            history.save()
        except Exception as e:
            print(f"[History] Could not register the files: {e}")

    def _outline_of(self, path: Path, text: str | None = None):
        """
        Inputs: path (Path); text (str|None) - its content (None = read it now).
        Output: (text, root) - the content and its file_outline tree; root is None for
        a file without a hierarchy, text is None when the file cannot be read.
        """
        if text is None:
            try:
                text = Path(path).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                return None, None
        return text, file_outline.build(Path(path), text, getattr(self, "script_helper", None))

    def note_files_changed(self, paths) -> None:
        """
        Inputs: paths (Iterable[Path]) - files an LLM reply just wrote, created or
        deleted.
        Output: None. Their send records follow the change: the hierarchy becomes
        unasked when its titles changed, every sent part whose text changed (or that is
        gone) becomes unasked; asked ones stay asked (they are read from disk
        when they go out). A deleted file: everything unasked. Never raises.
        """
        history = getattr(self, "file_history", None)
        if history is None:
            return
        changed = False
        for p in dict.fromkeys(Path(x) for x in paths or []):
            try:
                rec = history.files.get(history.key(p), {}).get("send")
                if not rec:
                    continue
                text, root = self._outline_of(p) if p.is_file() else (None, None)
                hier = rec.get("hierarchy") or {}
                if hier.get("state") == self.SEND_SENT and (
                        root is None or self._hierarchy_sig(root) != hier.get("sig")):
                    hier["state"] = self.SEND_UNASKED
                    changed = True
                for key, part in (rec.get("parts") or {}).items():
                    if part.get("state") != self.SEND_SENT:
                        continue
                    now = None
                    if text is not None and key == "[all]":
                        now = self._sig(text)
                    elif text is not None and root is not None:
                        node = file_outline.find(root, self._split_part_key(key))
                        now = self._sig(file_outline.extract(text, node)) if node else None
                    if now is None or now != part.get("sig"):
                        part["state"] = self.SEND_UNASKED
                        changed = True
            except Exception as e:
                print(f"[History] Could not update the send record of {p.name}: {e}")
        if changed:
            history.save()

    @staticmethod
    def _split_part_key(key: str) -> list[str]:
        """
        Inputs: key (str) - a part's record key, e.g. "[class, A][function, f]".
        Output: list[str] - its titles, e.g. ["[class, A]", "[function, f]"].
        """
        return re.findall(r"\[\[?[^\[\]]*\]?\]", key) or [key]

    def _run_marks(self, marks: list[tuple]) -> None:
        """
        Inputs: marks (list[tuple]) - what a message that has just gone out held:
        ("hierarchy", path, sig), ("part", path, key, sig) or ("full", path).
        Output: None. Marks each as sent (the whole file also in the file history,
        FileHistory.mark_sent). Never raises.
        """
        history = getattr(self, "file_history", None)
        for mark in marks:
            try:
                if mark[0] == "hierarchy":
                    self._set_send(mark[1], "hierarchy", self.SEND_SENT, mark[2], save=False)
                elif mark[0] == "part":
                    self._set_send(mark[1], "part", self.SEND_SENT, mark[3], key=mark[2],
                                   save=False)
                elif mark[0] == "full":
                    if history is not None:
                        history.mark_sent(mark[1])
                    try:
                        text = Path(mark[1]).read_text(encoding="utf-8")
                        self._set_send(mark[1], "part", self.SEND_SENT, self._sig(text),
                                       key="[all]", save=False)
                    except (OSError, UnicodeDecodeError):
                        pass
            except Exception as e:
                print(f"[History] Could not record what was sent: {e}")
        if history is not None and marks:
            history.save()

    # ------------------------------------------------------------------
    # Requests left unanswered when a chat was left (resume)
    # ------------------------------------------------------------------
    # While send_pending_files answers them: whole files to send as they are (resolved
    # paths), and whether a missing part gets RESUME_PARTS_MISSING_NOTE.
    _whole_paths: frozenset = frozenset()
    _pending_answer = False

    def _sent_whole(self, path) -> bool:
        """
        Inputs: path (str|Path) - a file about to be answered.
        Output: bool - it is one of send_pending_files' whole files (changed offline):
        it goes out complete, whatever was asked for it.
        """
        if not self._whole_paths:
            return False
        try:
            return Path(path).resolve() in self._whole_paths
        except OSError:
            return False

    @staticmethod
    def _key_titles(key: str) -> list[str]:
        """
        Inputs: key (str) - a send record's part key (_part_key).
        Output: list[str] - the request path it came from: ["all"] for "[all]", the
        start section's title alone, else every "[kind, name]" of the key in order.
        """
        if key == "[all]":
            return ["all"]
        if key == file_outline.START_TITLE:
            return [key]
        return re.findall(r"\[[^\[\]]*\]", key) or [key]

    def pending_requests(self, root: str | Path) -> dict[str, list[list[str]]]:
        """
        Inputs: root (str|Path) - the project folder.
        Output: dict - {path relative to root: request paths} of everything the send
        records (file history "send", taken over from the chat's earlier session) still
        hold as "asked": what the LLM asked for and never got, because the chat was left
        first. A file with asked parts gets those parts (["all"] = the whole file); one
        with only its hierarchy asked gets [] (= the hierarchy). Files outside root are
        left out; a file that no longer exists is kept (the answer says it is not
        there). {} without a file history. Never raises.
        """
        history = getattr(self, "file_history", None)
        if history is None:
            return {}
        base = Path(root).expanduser().resolve()
        out: dict[str, list[list[str]]] = {}
        try:
            for key, rec in history.files.items():
                send = rec.get("send") if isinstance(rec, dict) else None
                if not isinstance(send, dict):
                    continue
                parts = [self._key_titles(k) for k, e in (send.get("parts") or {}).items()
                         if isinstance(e, dict) and e.get("state") == self.SEND_ASKED]
                hier = send.get("hierarchy") or {}
                if not parts and hier.get("state") != self.SEND_ASKED:
                    continue
                try:
                    rel = Path(key).relative_to(base).as_posix()
                except ValueError:
                    continue
                out[rel] = [["all"]] if ["all"] in parts else parts
        except Exception as e:
            print(f"[Resume] Could not read the requests left unanswered: {e}")
        return out

    def seen_files(self, root: str | Path) -> set[str]:
        """
        Inputs: root (str|Path) - the project folder.
        Output: set[str] - the files (relative to root, posix) the LLM has seen in this
        chat: any version of theirs was sent whole (status "sent"), or their hierarchy
        or any part of them was sent (send records "sent"), or the LLM wrote them itself
        (a version with source "llm change"); taken over from the chat's
        earlier sessions too. Only these files' offline changes are shown to a resumed
        chat (as a diff). Never raises.
        """
        history = getattr(self, "file_history", None)
        if history is None:
            return set()
        base = Path(root).expanduser().resolve()
        out: set[str] = set()
        try:
            for key, rec in history.files.items():
                if not isinstance(rec, dict):
                    continue
                send = rec.get("send") if isinstance(rec.get("send"), dict) else {}
                states = [(send.get("hierarchy") or {}).get("state"),
                          *(e.get("state") for e in (send.get("parts") or {}).values()
                            if isinstance(e, dict))]
                seen = (self.SEND_SENT in states
                        or any(isinstance(v, dict) and (v.get("status") == SENT
                                                        or v.get("source") == "llm change")
                               for v in rec.get("versions") or []))
                if not seen:
                    continue
                try:
                    out.add(Path(key).relative_to(base).as_posix())
                except ValueError:
                    continue
        except Exception as e:
            print(f"[Resume] Could not read which files were sent: {e}")
        return out

    async def send_pending_files(self, request: dict[str, list[list[str]]],
                                 root: str | Path, note: str | None = None,
                                 whole=()) -> str:
        """
        Inputs: request (dict) - pending_requests() result (maybe changed by the
        caller); root (str|Path) - the project folder; note (str|None) - text put
        before the files (the resume notice, or RESUME_CONTINUE_PROMPT); whole
        (Iterable[str]) - files of request (relative to root) changed offline: they go
        out complete, as they are now (no hierarchy first, no parts).
        Output: str - the LLM's reply. Answered like any request (upload_local_files:
        read from disk now, marked "sent" once their message has gone out); a part that
        is no longer in its file is named with RESUME_PARTS_MISSING_NOTE.
        """
        base = Path(root).expanduser().resolve()
        self._whole_paths = frozenset((base / rel).resolve() for rel in whole)
        self._pending_answer = True
        try:
            return await self.upload_local_files(
                {rel: ([["all"]] if rel in set(whole) else asked)
                 for rel, asked in request.items()}, base, note=note)
        finally:
            self._whole_paths, self._pending_answer = frozenset(), False

    def _hierarchy_shown(self, path: Path) -> bool:
        """
        Inputs: path (Path) - a requested file.
        Output: bool - its hierarchy, as it is now, was already sent in this chat.
        """
        send = self._send_rec(path)
        if not send or send["hierarchy"].get("state") != self.SEND_SENT:
            return False
        _, root = self._outline_of(path)
        return root is not None and self._hierarchy_sig(root) == send["hierarchy"].get("sig")

    def _mark_hierarchy(self, path: Path) -> None:
        """
        Inputs: path (Path) - a file whose current hierarchy has gone to the chat.
        Output: None. Records it as sent (send record). Never raises.
        """
        _, root = self._outline_of(path)
        if root is not None:
            self._set_send(path, "hierarchy", self.SEND_SENT, self._hierarchy_sig(root))

    # ------------------------------------------------------------------
    # Earlier versions of a file
    # ------------------------------------------------------------------
    def _version_block(self, name: str, path: Path, text: str, want: str) -> str:
        """
        Inputs: name (str) - the file as asked; path (Path); text (str) - its content
        now; want (str) - "previous" or a version number (from [version: ...]).
        Output: str - the asked version's whole content from the file history
        ("### This is my file content: <name> (version N ...; NOT the current file)"),
        with the list of kept versions; a note when there is no such version.
        """
        history = getattr(self, "file_history", None)
        versions = list(history.versions(path)) if history is not None else []
        now = hashlib.sha256(text.encode("utf-8")).hexdigest()
        listed = ", ".join(f"v{v['version']} ({v.get('source', '')}, {v.get('time', '')})"
                           for v in versions) or "none"
        pick = None
        want = (want or "previous").strip().lower().lstrip("v")
        if want.isdigit():
            pick = next((v for v in versions if v["version"] == int(want)), None)
        else:
            pick = next((v for v in reversed(versions) if v["hash"] != now), None)
        data = history.blob_bytes(pick["hash"]) if (history is not None and pick) else None
        if pick is None or data is None:
            return ("\n" + self.VERSION_NONE_NOTE.format(name=name) + "\n"
                    + self.VERSION_LIST_NOTE.format(name=name, versions=listed))
        body = data.decode("utf-8", "replace")
        print(f"[Upload] {name}: version {pick['version']} from the file history")
        return (f"\n### This is my file content: {name} (version {pick['version']}, "
                f"{pick.get('source', '')}, {pick.get('time', '')}; NOT the current file)\n"
                f"{body}\n" + self.VERSION_LIST_NOTE.format(name=name, versions=listed))

    @classmethod
    def _version_wanted(cls, paths: list[list[str]]) -> str | None:
        """
        Inputs: paths (list[list[str]]) - what was asked for one file.
        Output: str|None - "previous" / "3" for a [version: ...] request, else None.
        """
        for p in paths:
            if len(p) == 1 and p[0].lower().startswith(cls.VERSION_WORD):
                rest = p[0][len(cls.VERSION_WORD):].strip(" :=")
                return rest or "previous"
        return None

    @classmethod
    def request_prose(cls, response_text: str) -> list[tuple[str, str]]:
        """
        Inputs: response_text (str) - a reply that is a ### I need request.
        Output: list[(name, text)] - for each file request line, the words after the
        file name that are neither a [kind, name] part nor a list separator (e.g.
        "(the complete original file ...)"); [] when there are none.
        """
        m = cls.control_match(cls.EXTRA_SCRIPT_RE, response_text or "")
        if not m:
            return []
        out = []
        for spec in cls.extra_request_lines(m.group(0)):
            item = cls.NEED_ITEM_RE.match(spec)
            rest = item.group("rest").strip() if item else spec
            head = cls._request_head(rest)
            if not head:
                continue
            tail = re.sub(r"\[[^\[\]]*\]|\[|\]", " ", rest[head.end():])
            tail = " ".join(tail.replace(":", " ").replace(",", " ").split())
            if re.search(r"[A-Za-z]{2,}", tail):
                out.append((head.group("path").rstrip("."), tail))
        return out

    def _answer_block(self, name: str, path: Path, text: str,
                      paths: list[list[str]]) -> tuple[str, bool, list[tuple]]:
        """
        Inputs: name (str) - the file as asked; path (Path) - where it is; text
        (str) - its content, read now; paths (list[list[str]]) - what was asked for it
        (parse_extra_file_request: [] = no brackets, [["all"]], [["hierarchy"]],
        [["version: previous"]], or title paths such as [["[h2, Install]", "[h3, Linux]"]]).
        Output: (block, whole, marks) - the text to paste for this file, whether it is
        the whole file, and what to mark as sent once the message holding it has gone
        out (_run_marks). Nothing is marked here.
          * [version: ...]: that earlier version from the file history (_version_block);
          * an empty file, or one without a hierarchy (.txt, .json, config files ...):
            the whole file;
          * the hierarchy not sent yet, or changed since it was sent: only the
            hierarchy (with line ranges and sizes), whatever was asked
            (FIRST_REQUEST_NOTE names what was not sent yet);
          * otherwise: [all] the whole file; title paths only those parts (a path not
            found is named with PARTS_MISSING_NOTE and the hierarchy is added); no
            brackets or [hierarchy] the hierarchy again.
        """
        whole = f"\n### This is my file content: {name}\n{text}"
        version = self._version_wanted(paths)
        if version is not None:
            return self._version_block(name, path, text, version), False, []
        if self._sent_whole(path):             # pending on resume and changed offline
            return whole, True, [("full", path)]
        if not text.strip():
            return self._empty_file_block(name), True, [("full", path)]
        root = file_outline.build(path, text, getattr(self, "script_helper", None))
        if root is None:
            return whole, True, [("full", path)]

        sig = self._hierarchy_sig(root)
        send = self._send_rec(path) or {"hierarchy": {}}
        hier_rec = send["hierarchy"]
        stale = not (hier_rec.get("state") == self.SEND_SENT and hier_rec.get("sig") == sig)
        explicit = [file_outline.HIERARCHY] in paths
        parts = [p for p in paths if p not in (["all"], [file_outline.HIERARCHY])]

        n_lines = len(text.splitlines())
        hierarchy = (f"\n### This is my file hierarchy: {name} ({len(text):,} chars, "
                     f"{n_lines} lines)\n" + file_outline.render(root, text)
                     + (("\n" + self.HIERARCHY_NOTE.format(name=name))
                        if self.HIERARCHY_NOTE else ""))
        hier_mark = ("hierarchy", path, sig)
        if self.HIERARCHY_FIRST and stale:
            asked = [p for p in paths if p != [file_outline.HIERARCHY]]
            why = (self.FIRST_REQUEST_WHY_CHANGED if hier_rec.get("sig")
                   else self.FIRST_REQUEST_WHY_NEW)
            print(f"[Upload] {name}: hierarchy first ({why})")
            note = ""
            if asked:
                shown = ", ".join("[all]" if p == ["all"] else "".join(p) for p in asked)
                note = "\n" + self.FIRST_REQUEST_NOTE.format(name=name, why=why, asked=shown)
            return hierarchy + note, False, [hier_mark]
        if ["all"] in paths:
            return whole, True, [("full", path)]

        blocks, not_found, marks = [], [], []
        for titles in parts:
            node = file_outline.find(root, titles)
            if node is None:
                not_found.append("".join(titles))
                continue
            body = file_outline.extract(text, node)
            blocks.append(f"\n### This is my file content: {name}: {self._part_key(titles)} "
                          f"(lines {node['start']}-{node['end']})\n" + body)
            marks.append(("part", path, self._part_key(titles), self._sig(body)))
        if not_found:
            missing_note = (self.RESUME_PARTS_MISSING_NOTE if self._pending_answer
                            else self.PARTS_MISSING_NOTE)
            blocks.append("\n" + missing_note.format(name=name, parts=", ".join(not_found)))
        if not blocks or not_found or explicit:
            blocks.append(hierarchy)
            marks.append(hier_mark)
        print(f"[Upload] {name}: "
              + (f"{len(parts) - len(not_found)} part(s)" if parts else "hierarchy")
              + (f", not found: {not_found}" if not_found else ""))
        return "".join(blocks), False, marks

    # What "### I need: file summary: <file>" asks for (parse_extra_file_request).
    SUMMARY_PATH = ["summary"]
    ROWS_CUT_NOTE = (
        "Only the first {n} of the {rows:,} rows of `{name}` are shown. For other rows "
        "or columns send a table query (### This is a table query: {name}), e.g. "
        "SELECT ... FROM {source} WHERE ... LIMIT {n}."
    )
    JSON_SAMPLED_NOTE = (
        "`{name}` holds {items:,} values (more than {limit}), so it was shortened: every "
        "key chain appears once with one example (an array keeps its first item and "
        "every item that adds a key). For how often each key occurs ask for "
        "### I need: file summary: {name}; for specific records send a table query "
        "with read_json('{name}')."
    )

    @staticmethod
    def is_data_file(path: str | Path) -> bool:
        """
        Inputs: path (str|Path).
        Output: bool - a table / database file (table_helper.TABLE_EXTS) or a JSON
        data file (.json / .jsonl / .ndjson): asked for, it gets its summary or a
        preview of its rows / values, never the raw file.
        """
        from local import data_preview      # imported here: no new top-level import
        return table_helper.is_table(path) or data_preview.is_json_data(path)

    def _data_file_mode(self, path: str | Path, asked: list[list[str]]) -> str | None:
        """
        Inputs: path (str|Path) - a requested file; asked - what was asked for it
        (parse_extra_file_request: [["summary"]], [["hierarchy"]], [["all"]] for
        "file content", title paths, or [] for the old request without brackets).
        Output: str | None - "summary" (file summary / file hierarchy / title paths),
        "content" (file content) or None when it is not a data file (is_data_file).
        The old request without brackets: the summary for a binary table or a text
        table / JSON file of at least HIERARCHY_MIN_CHARS, else the content.
        """
        from local import data_preview      # imported here: no new top-level import
        if not self.is_data_file(path):
            return None
        if any(p != ["all"] for p in asked):
            return "summary"
        if asked:
            return "content"
        if Path(path).suffix.lower() not in (data_preview.TEXT_TABLE_EXTS
                                             + data_preview.DATA_JSON_EXTS):
            return "summary"
        try:
            big = Path(path).stat().st_size >= self.HIERARCHY_MIN_CHARS
        except OSError:
            big = False
        return "summary" if big else "content"

    @staticmethod
    def _rel_to_root(path: Path, root: str | Path) -> str:
        """Inputs: path (Path); root (str|Path). Output: str - path relative to root
        (posix), or the absolute path when it is outside."""
        try:
            return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
        except ValueError:
            return str(Path(path).resolve())

    def _data_block(self, name: str, path: Path, root: str | Path,
                    mode: str) -> tuple[str, bool] | None:
        """
        Inputs: name (str) - the file as asked; path (Path) - where it is; root
        (str|Path) - the project root; mode (str) - "summary" or "content"
        (_data_file_mode).
        Output: (block, whole) | None - the text to paste and whether it is the whole
        file; None when it cannot be read that way (not valid JSON, duckdb missing,
        an empty file ...): the caller then sends the file as before.
          * JSON summary: the merged key tree (data_preview.json_summary).
          * JSON content: the whole file when it holds at most
            data_preview.MAX_JSON_ITEMS values, else one example per key chain
            (data_preview.json_content) and JSON_SAMPLED_NOTE.
          * table summary: sheets / tables, row counts, columns, types
            (_table_schema_block).
          * .csv / .tsv content: the file when it has at most
            data_preview.MAX_ROW_DISPLAY records, else the header and the first
            MAX_ROW_DISPLAY records as written, and ROWS_CUT_NOTE.
          * binary table content (.xlsx, .parquet, databases): each table's first
            MAX_ROW_DISPLAY rows as CSV (table_helper.rows), ROWS_CUT_NOTE when cut.
        Blocking (file reads, DuckDB subprocess): call it in a thread.
        """
        from local import data_preview      # imported here: no new top-level import
        ext = path.suffix.lower()
        n = data_preview.MAX_ROW_DISPLAY
        if data_preview.is_json_data(path) or ext in data_preview.TEXT_TABLE_EXTS:
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                return None
            if not text.strip():
                return None
        if data_preview.is_json_data(path):
            try:
                if mode == "summary":
                    value = data_preview.load_json(text, path)
                    print(f"[Upload] {name}: JSON summary")
                    return (f"\n### This is my file summary: {name} (JSON, "
                            f"{data_preview.count_items(value):,} values)\n"
                            + data_preview.json_summary(value)), False
                content, items, whole = data_preview.json_content(text, path)
            except ValueError as e:
                print(f"[Upload] {name}: not valid JSON ({e}); sending the file.")
                return None
            if whole:
                return f"\n### This is my file content: {name}\n{content}", True
            print(f"[Upload] {name}: {items:,} JSON values; one example per key chain")
            return (f"\n### This is my file content: {name} (shortened: one example per "
                    f"key chain)\n{content}\n"
                    + self.JSON_SAMPLED_NOTE.format(name=name, items=items,
                                                    limit=data_preview.MAX_JSON_ITEMS)), False
        if mode == "summary":
            block = self._table_schema_block(name, path, root)
            return (block, False) if block is not None else None
        rel = self._rel_to_root(path, root)
        source = f"read_csv('{rel}')"
        if ext in data_preview.TEXT_TABLE_EXTS:
            head, rows, cut = data_preview.csv_head(text, path, n)
            if not cut:
                return f"\n### This is my file content: {name}\n{text}", True
            print(f"[Upload] {name}: first {n} of {rows:,} rows")
            return (f"\n### This is my file content: {name} (first {n} of {rows:,} rows)\n"
                    f"{head.rstrip()}\n"
                    + self.ROWS_CUT_NOTE.format(n=n, rows=rows, name=name, source=source)), False
        res = table_helper.rows(rel, root)
        if not res.get("ok"):
            print(f"[Upload] {name}: rows unavailable "
                  f"({res.get('error', '').strip().splitlines()[-1:] or '?'}); sending the file.")
            return None
        print(f"[Upload] {name}: table rows" + (" (cut)" if res.get("more") else ""))
        block = f"\n### This is my file content: {name} (a table)\n{res.get('text', '').rstrip()}"
        if res.get("more"):
            block += ("\n" + f"Only the first {n} rows of each table are shown. For other "
                      f"rows or columns send a table query (### This is a table query: "
                      f"{name}) - the SQL source of each table is in "
                      f"### I need: file summary: {name}.")
        return block, False

    MISSING_FILES_NOTE = (
        "These files do not exist in the project: {names}. Do not ask for them "
        "again. Only the files listed in the structure tree exist; create every "
        "file that is missing now with '### This is a newfile code' windows and "
        "give the changes in the required format."
    )

    # Longest full traceback sent for "### I need: full traceback" (its end is kept).
    FULL_TRACEBACK_MAX_CHARS = 12_000

    def _full_traceback_text(self) -> str:
        """
        Inputs: none.
        Output: str - every whole traceback the last check sent shortened
        (self.full_tracebacks), each under the name of the program that failed and
        cut to its last FULL_TRACEBACK_MAX_CHARS characters; a note when there is none.
        """
        if not self.full_tracebacks:
            return ("(none: the last check sent no shortened traceback - the error you "
                    "got is already complete)")
        parts = []
        for tb in self.full_tracebacks:
            text = str(tb.get("text") or "").strip()
            if len(text) > self.FULL_TRACEBACK_MAX_CHARS:
                text = "...(earlier output cut)...\n" + text[-self.FULL_TRACEBACK_MAX_CHARS:]
            parts.append(f"{tb.get('label') or 'program'}:\n{text}")
        return "\n\n".join(parts)

    def _need_blocks(self, keys) -> list[str]:
        """
        Inputs: keys (list[str]) - request keys of the non-file items asked for
        (NEED_FOLDER, NEED_TASK, NEED_TASK_LIST, NEED_TRACEBACK;
        parse_extra_file_request).
        Output: list[str] - one answer per key, in order: "### This is my folder
        hierarchy:" + the folder tree (folder_hierarchy_provider), "### This is my
        session task:" + session_task, "### This is my current task list:" + the
        checklist JSON (task_list_provider), "### This is my full traceback:" + the
        whole tracebacks of the last check (_full_traceback_text); a short note in
        place of what this session cannot give (no task set, no checklist yet).
        Never raises.
        """
        def call(provider):
            """Inputs: provider (callable|None). Output: str|None - its result, None on error."""
            try:
                return provider() if callable(provider) else None
            except Exception as e:
                print(f"[Upload] Could not build the answer: {e}")
                return None

        out = []
        for key in keys:
            if key == self.NEED_FOLDER:
                text = call(self.folder_hierarchy_provider) or "(not available here)"
                out.append(f"\n### This is my folder hierarchy:\n{text}")
            elif key == self.NEED_TASK:
                text = (self.session_task or "").strip() or "(not available here)"
                out.append(f"\n### This is my session task:\n{text}")
            elif key == self.NEED_TASK_LIST:
                text = call(self.task_list_provider) or (
                    "(none yet: you have not sent a task checklist)")
                out.append(f"\n### This is my current task list:\n{text}")
            elif key == self.NEED_TRACEBACK:
                out.append(f"\n### This is my full traceback:\n{self._full_traceback_text()}")
            print(f"[Upload] {key.lstrip('@')}")
        return out

    ALREADY_SENT_NOTE = (
        "Already sent earlier in this chat and not changed since: {names}. Do not ask "
        "for them again: find them in the chat history (look for '### This is my "
        "file content: <path>'). Only if you really cannot find one, ask once more and it is sent "
        "again."
    )

    async def upload_local_files(
        self,
        request: dict[str, list[str]],
        search_root: str | Path = ".",
        note: str | None = None,
    ) -> str:
        """
        Inputs: request (dict) - {script_name: [symbols]}, in the order asked;
        search_root (str|Path); note (str|None) - extra text sent with the files.
        Output: str - the LLM's reply (to the last message).
        What was asked for is first written down in the send records (every item
        "asked", _set_send), nothing is read yet. Then the answer is built one file
        at a time, in the order asked, each file READ FROM DISK only at the moment its
        block is composed (_compose_file: the hierarchy, the parts, the whole file, a
        data file's summary / rows, or an earlier version; _answer_block). Blocks are
        packed into messages of at most INLINE_MAX_CHARS: when the next block does not
        fit, the message so far is sent at once with MORE_FILES_NOTE (send_waiting) and
        the block is composed again for the next message - so a file the LLM changed in
        its reply to that message (applied right away, see send_waiting) goes out in
        its newest version. Each block's items become "sent" only once the message
        holding it has gone out (_run_marks). The last message carries the notes and
        gets the real reply.
        With SPLIT_LARGE_FILES on, a whole text file longer than the composer cap
        (or too big for one message) is pasted in parts cut at line ends
        (_send_file_parts: one message per part); a hierarchy / parts answer too big
        for one message too. Non-text files are attached (verified); when the
        attachment does not appear, a text file is pasted in parts, others only if
        they still fit, else listed as not sent (PARTIAL_FILES_NOTE).
        Files that do not exist are named in MISSING_FILES_NOTE; files of the Ignore
        list are never sent. A request for the WHOLE file whose current version was
        already sent in this chat is not sent again (ALREADY_SENT_NOTE; asked once
        more after that, it is sent); hierarchy, part and version requests always are.
        Text after a file name that is not a part (request_prose, set by
        resolve_file_requests in self._request_prose) is named in REQUEST_PROSE_NOTE.
        An answer that holds a hierarchy or parts counts as partial
        (self._last_upload_partial).
        """
        # "### I need: folder hierarchy / session task / current task list": not files.
        specials = [k for k in request if k in self.NEED_SPECIAL.values()]
        request = {k: v for k, v in request.items() if k not in specials}
        found, missing = self.search_local_files(request, search_root)

        for name, path in found.items():
            print(f"[Upload] {name} -> {path}")
        for name, reason in missing.items():
            print(f"[Upload] {name}: {reason}")

        history = self.file_history
        already: list[str] = []
        for name, path in list(found.items()):
            path = Path(path)
            asked = request.get(name, [])
            text = self._read_text(path)
            root = (file_outline.build(path, text, getattr(self, "script_helper", None))
                    if text is not None else None)
            shown = root is not None and self._hierarchy_shown(path)
            # Only a request that will get the WHOLE file can be "already sent": a file
            # without a hierarchy, or [all] once its current hierarchy is in the chat.
            whole_next = not self._version_wanted(asked) and (
                root is None or (shown and bool(asked) and all(p == ["all"] for p in asked)))
            if whole_next and history.ask(path) == "already sent":
                already.append(name)
                del found[name]
                print(f"[Upload] {name}: already sent earlier in this chat (unchanged)")
                continue
            if not whole_next:
                history.record(path, "asked", status=ASKED, save=False)
                history.files.setdefault(history.key(path), {"versions": []})["asked"] = True
            # what was asked is "asked" until the message holding it has gone out
            if root is not None and not shown:
                self._set_send(path, "hierarchy", self.SEND_ASKED, save=False)
            for p in asked:
                if p and p != [file_outline.HIERARCHY] and not self._version_wanted([p]):
                    self._set_send(path, "part", self.SEND_ASKED,
                                   key=self._part_key(p), save=False)
        history.save()

        not_there = [n for n, reason in missing.items() if reason == "file not found"]
        lines = [note] if note else []
        lines += self._need_blocks(specials)
        if missing:
            lines.append("Could not provide:")
            lines += [f"- {name}: {reason}" for name, reason in missing.items()]
        if not_there:
            lines.append(self.MISSING_FILES_NOTE.format(names=", ".join(not_there)))
        if already:
            lines.append(self.ALREADY_SENT_NOTE.format(
                names=", ".join(f"`{n}`" for n in already)))
        for name, text in getattr(self, "_request_prose", None) or []:
            lines.append(self.REQUEST_PROSE_NOTE.format(name=name, text=text[:200]))
        self._request_prose = []
        self._last_upload_partial = False
        self._waiting_used = False             # set by send_waiting (a part was sent ahead)
        if not found:
            return await self.send_capped("\n".join(lines))

        limit = self.INLINE_MAX_CHARS
        # Keep room for the "not sent yet" note in case it is needed.
        budget = limit - len(self.PARTIAL_FILES_NOTE) - sum(len(n) + 2 for n in found)
        used = len("\n".join(lines))
        room = budget - used                   # for the blocks of one message

        def fits(block: str) -> bool:
            """Inputs: block (str) - text to add to the last message. Output: bool."""
            return used + 1 + len(block) + sum(1 + len(b) for b in group) <= budget

        def content_block(name: str, text: str) -> str:
            """Inputs: name (str), text (str). Output: str - the pasted block for one file."""
            if not text.strip():
                return self._empty_file_block(name)
            return f"\n### This is my file content: {name}\n{text}"

        group: list[str] = []                  # blocks of the message being filled
        group_marks: list[tuple] = []          # what they hold (marked once it is sent)
        outlined = False                       # some file got a hierarchy or parts
        deferred: list[str] = []
        to_attach: dict[str, Path] = {}
        texts: dict[str, str] = {}             # text files among to_attach (can be split)

        async def flush() -> None:
            """
            Inputs: none. Output: None. Sends the message filled so far ahead (more
            follows: MORE_FILES_NOTE) and marks what it held as sent.
            """
            if not group:
                return
            print(f"[Upload] Files message sent ahead ({len(group)} block(s)); "
                  "the rest follow.")
            await self.send_waiting("\n".join(group).lstrip("\n") + "\n\n"
                                    + self.MORE_FILES_NOTE)
            self._run_marks(group_marks)
            group.clear()
            group_marks.clear()

        names = list(found)
        for name in names:
            path = Path(found[name])
            asked = request.get(name, [])
            composed = await self._compose_file(name, path, asked, search_root, budget)
            kind = composed[0]
            if kind == "block" and group and sum(1 + len(b) for b in group) + 1 \
                    + len(composed[1]) > room:
                await flush()                  # then read the file again: it may have changed
                composed = await self._compose_file(name, path, asked, search_root, budget)
                kind = composed[0]
            if kind == "block":
                _, block, whole, marks = composed
                outlined = outlined or not whole
                group.append(block)
                group_marks.extend(marks)
            elif kind in ("split_whole", "split_only"):
                await flush()
                if kind == "split_whole":
                    _, text, marks = composed
                    last = await self._send_file_parts(name, text,
                                                       self._split_part_size(budget))
                    what = f"`{name}` was sent in parts in the messages above."
                else:
                    _, block, marks = composed
                    outlined = True
                    last = await self._send_file_parts(f"{name} (requested parts)", block,
                                                       budget - self.PART_HEAD_ROOM)
                    what = f"The requested parts of `{name}` were sent in the messages above."
                if not fits(last):             # last part as its own message too
                    await self.send_waiting(last.lstrip("\n") + "\n\n" + self.PART_WAIT_NOTE)
                    self._run_marks(marks)
                    last = f"\n({what})"
                    marks = []
                group.append(last)
                group_marks.extend(marks)
            else:                              # "attach"
                _, text = composed
                to_attach[name] = path
                if text is not None:
                    texts[name] = text

        for block in group:
            lines.append(block)
            used += 1 + len(block)
        group.clear()

        if to_attach:
            try:
                await self._attach_files(list(to_attach.values()))
                if await self._attachments_visible(list(to_attach.values())):
                    lines.append("Attached files: " + ", ".join(to_attach))
                    group_marks.extend(("full", p) for p in to_attach.values())
                    to_attach = {}
                else:
                    print("[Upload] Attachment did not appear; pasting contents instead.")
            except Exception as e:
                print(f"[Upload] Attaching failed ({e}); pasting contents instead.")
            part_size = budget - self.PART_HEAD_ROOM
            for name, path in to_attach.items():
                if name in texts and part_size > 0:    # too big for any message: in parts
                    block = await self._send_file_parts(name, texts[name], part_size)
                    if not fits(block):                # last part as its own message too
                        await self.send_waiting(block.lstrip("\n") + "\n\n"
                                                + self.PART_WAIT_NOTE)
                        block = f"\n(`{name}` was sent in parts in the messages above.)"
                    lines.append(block)
                    used += 1 + len(block)
                    group_marks.append(("full", path))
                    continue
                block = content_block(
                    name, Path(path).read_text(encoding="utf-8", errors="replace"))
                if fits(block):
                    lines.append(block)
                    used += 1 + len(block)
                    group_marks.append(("full", path))
                else:
                    deferred.append(name)

        self._last_upload_partial = bool(deferred) or outlined
        if deferred:
            print(f"[Upload] Message limit ({limit} chars) reached; not sent yet: {deferred}")
            lines.append("\n" + self.PARTIAL_FILES_NOTE.format(
                limit=limit, names=", ".join(deferred)))

        self._run_marks(group_marks)           # held-back files stay "asked"
        block, pending = self._queue_status_block()
        if pending:
            lines.append("\n" + block + "\n" + self.QUEUE_REMINDER)
        if self._waiting_used:                 # the earlier messages asked for the wait signal
            lines.append("\n" + LAST_PART_NOTE)
        return await self.send_capped("\n".join(lines))

    @staticmethod
    def _read_text(path) -> str | None:
        """Inputs: path (str|Path). Output: str|None - its text, None when it is not UTF-8 text."""
        try:
            return Path(path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None

    async def _compose_file(self, name: str, path: Path, asked: list[list[str]],
                            search_root, budget: int) -> tuple:
        """
        Inputs: name (str) - the file as asked; path (Path); asked (list[list[str]]) -
        what was asked for it; search_root (str|Path); budget (int) - characters one
        message may hold.
        Output: tuple - how this file goes out, read from disk NOW:
          ("block", block, whole, marks)   pasted into the current message;
          ("split_whole", text, marks)     a whole text file sent in line-cut parts;
          ("split_only", block, marks)     a hierarchy / parts answer too big for a message;
          ("attach", text | None)          attached (text kept when it is a text file).
        """
        mode = self._data_file_mode(path, asked)
        if mode:
            data = await asyncio.to_thread(self._data_block, name, path, search_root, mode)
            if data is not None:               # a data file: its summary or its rows / values
                block, whole = data
                marks = [("full", path)] if whole else []
                if len(block) > budget:        # too big for one message: in parts
                    return ("split_only", block.lstrip("\n"), marks)
                return ("block", block, whole, marks)
        # "file summary" of a file that is not data: its hierarchy.
        asked = [[file_outline.HIERARCHY] if p == self.SUMMARY_PATH else p for p in asked]
        text = self._read_text(path)
        if text is None:
            return ("attach", None)
        block, whole, marks = self._answer_block(name, path, text, asked)
        if whole and (self._should_split(text)
                      or (self.SPLIT_LARGE_FILES and len(block) > budget)):
            return ("split_whole", text, marks)
        if len(block) > budget:                # too big for any message
            if whole:
                return ("attach", text)
            return ("split_only", block.lstrip("\n"), marks)
        return ("block", block, whole, marks)

    async def _attachments_visible(self, paths: list[Path], timeout_s: int = 20) -> bool:
        """
        Inputs: paths (list[Path]) - files just attached; timeout_s (int, sec).
        Output: bool - True once every file name is visible on the page
        (the composer's attachment chip), False after timeout_s.
        """
        for _ in range(timeout_s * 2):
            try:
                body = await self.page.locator("body").inner_text()
                if all(p.name in body for p in paths):
                    return True
            except Exception:
                pass
            await asyncio.sleep(0.5)
        return False

    MAX_PARTIAL_ROUNDS = 20   # cap on follow-up rounds caused by split (partial) answers
    # Safety cap on plain file requests answered in a row. They no longer use up
    # max_rounds (asking for files is not a working round), so this only stops an
    # LLM that keeps asking forever.
    MAX_FILE_REQUEST_ROUNDS = 99

    async def resolve_file_requests(
        self,
        solution: str,
        search_root: Path,
        max_rounds: int,
        note: str,
    ) -> tuple[str, bool]:
        """
        Inputs: solution (str) - latest LLM reply; search_root (Path);
        max_rounds (int) - kept for compatibility, no longer used: a reply that
        only asks for files does not count as a round; note (str) - text sent with
        files.
        Output: (solution, still_requesting) - the final reply and whether it is
        still an extra-file request when a safety cap was reached.
        Every file request is answered (upload_local_files). Plain requests are
        capped only by MAX_FILE_REQUEST_ROUNDS in a row; a request that follows a
        partial answer (hierarchy / parts / files held back by INLINE_MAX_CHARS)
        by MAX_PARTIAL_ROUNDS. A table query (parse_table_query: one SQL
        statement, run by DuckDB) is run and its result sent back - a Python query
        is refused, never run - (answer_table_query), up to MAX_TABLE_QUERIES in a
        row. still_requesting is also True when the reply is still a query after
        that cap.
        A file request or table query whose reply also holds a task checklist with
        every item "done" (reply_all_done) is NOT answered: the task is complete,
        so files asked for earlier that were never sent (held back by the message
        limit, or asked for again) do not keep the chat going. Then
        self.stopped_all_done is True and (solution, False) is returned; the
        pipeline treats the reply like "### task finished" (it checks the project
        and ends the run as usual).
        """
        rounds = partial_rounds = queries = 0
        self._last_upload_partial = False
        self.stopped_all_done = False
        while True:
            self.apply_no_need(solution, search_root)
            if ((self.parse_table_query(solution) or self.parse_extra_file_request(solution))
                    and self.reply_all_done(solution)):
                print("[Pipeline] The reply asks for files, but its task checklist marks "
                      "every item done: not sending them; the task is treated as finished.")
                self.stopped_all_done = True
                return solution, False
            query = self.parse_table_query(solution)
            if query:
                queries += 1
                if queries > self.MAX_TABLE_QUERIES:
                    print(f"[Pipeline] More than {self.MAX_TABLE_QUERIES} table queries "
                          "in a row; stopping.")
                    break
                print(f"\n[Pipeline] Table query {queries}/{self.MAX_TABLE_QUERIES} "
                      f"on {query['file'] or '(no file named)'}")
                answer = await asyncio.to_thread(self.answer_table_query, query, search_root)
                solution = await self.send_capped(answer)
                continue
            request = self.parse_extra_file_request(solution)
            if not request:
                break
            if self._last_upload_partial:
                partial_rounds += 1
                if partial_rounds > self.MAX_PARTIAL_ROUNDS:
                    print(f"[Pipeline] More than {self.MAX_PARTIAL_ROUNDS} follow-up file "
                          "requests in a row (safety cap); stopping.")
                    break
                label = f"follow-up {partial_rounds} (after a partial answer)"
            else:
                rounds += 1
                if rounds > self.MAX_FILE_REQUEST_ROUNDS:
                    print(f"[Pipeline] More than {self.MAX_FILE_REQUEST_ROUNDS} file "
                          "requests in a row (safety cap); stopping.")
                    break
                label = f"{rounds} (not counted as a round)"

            print(f"\n[Pipeline] Additional-file request {label}: {request}")
            self._request_prose = self.request_prose(solution)
            solution = await self.upload_local_files(
                request, search_root=search_root, note=note
            )

        return solution, bool(self.parse_extra_file_request(solution)
                              or self.parse_table_query(solution))

    @staticmethod
    def reply_all_done(text: str) -> bool:
        """
        Inputs: text (str) - raw LLM reply.
        Output: bool - True when the reply holds a task checklist window
        (### This is current task_checklist.json) that parses and marks every item
        "done" (any spelling normalize_status accepts); False
        without a checklist, for an unreadable one, or when an item is not done.
        """
        _, raw = split_checklist(text)
        if raw is None:
            return False
        items, error = parse_checklist(raw)
        return not error and bool(items) and all(v == DONE for v in items.values())

    MAX_TABLE_QUERIES = 10     # table queries answered in a row before giving up
    TABLE_QUERY_DONE_NOTE = ""   # nothing is added under a query result
    TABLE_SQL_FAIL_NOTE = (
        "Fix the query and send it again as one window: ### This is a table query: "
        "<file(s)>, then ONE read-only DuckDB SQL statement (SELECT / WITH / FROM / "
        "DESCRIBE / SUMMARIZE; files by path relative to the project root, e.g. "
        "FROM read_csv('data/x.csv'), read_xlsx('data/x.xlsx', sheet = 'S'); "
        "database files named on the header line are attached by their stem)."
    )
    TABLE_PY_REFUSED = (
        "### Python table queries are not run. Send the query as SQL instead, as one "
        "window: ### This is a table query: <file(s)>, then ONE read-only DuckDB SQL "
        "statement (e.g. SELECT ... FROM read_csv('data/x.csv') WHERE ... LIMIT 50)."
    )
    TABLE_SCHEMA_NOTE = ""       # nothing is added under a table's hierarchy

    def answer_table_query(self, query: dict, root: str | Path) -> str:
        """
        Inputs: query (dict) - from parse_table_query ({"lang", "file", "code"});
        root (str|Path) - the project root, the query's working folder.
        Output: str - the message to send back: the result (CSV, first
        table_helper.MAX_ROWS rows, with its size) and TABLE_QUERY_DONE_NOTE, or
        the error and TABLE_SQL_FAIL_NOTE. Runs with table_helper.run_sql
        (DuckDB, read-only, only files under root; the files on the header line
        that are databases are attached, .sql scripts loaded). A Python
        (csv-style) query is not run: TABLE_PY_REFUSED is sent instead.
        Blocking (subprocess), so call it in a thread.
        """
        if query.get("lang") != "sql":
            print("[Pipeline] Python table query refused (only SQL runs).")
            return self.TABLE_PY_REFUSED
        files = [f for f in table_helper.header_files(query.get("file", ""))
                 if Path(f).suffix.lower() in table_helper.DB_EXTS + table_helper.SCRIPT_EXTS
                 and (Path(root) / f).is_file()]
        res = table_helper.run_sql(query["code"], root, files)
        where = f" on `{query['file']}`" if query.get("file") else ""
        if not res.get("ok"):
            print(f"[Pipeline] Table query failed: {res.get('error', '')[-300:]}")
            return (f"### The table query{where} failed:\n```\n"
                    f"{res.get('error', '').rstrip()}\n```\n\n" + self.TABLE_SQL_FAIL_NOTE)
        desc = table_helper.result_text(res)
        print(f"[Pipeline] Table query result: {desc}")
        return (f"### Result of the table query{where} ({desc}):\n```\n"
                f"{res.get('text', '').rstrip()}\n```\n\n" + self.TABLE_QUERY_DONE_NOTE)

    def _table_schema_block(self, name: str, path: Path, root: str | Path) -> str | None:
        """
        Inputs: name (str) - the table as asked; path (Path) - where it is; root
        (str|Path) - the project root.
        Output: str | None - "### Hierarchy of table" with its sheets / tables
        (row counts, columns with types, first rows, the SQL source to query
        each with), plus TABLE_SCHEMA_NOTE;
        None when it cannot be read that way (duckdb missing, a bad
        file): the caller then sends the file as before. Blocking (subprocess).
        """
        root = Path(root).resolve()
        try:
            rel = Path(path).resolve().relative_to(root).as_posix()
        except ValueError:
            rel = str(Path(path).resolve())
        res = table_helper.schema(rel, root)
        if not res.get("ok"):
            print(f"[Upload] {name}: table structure unavailable "
                  f"({res.get('error', '').strip().splitlines()[-1:] or '?'}); sending the file.")
            return None
        print(f"[Upload] {name}: table structure")
        note = self.TABLE_SCHEMA_NOTE.format(name=name, rows=table_helper.MAX_ROWS)
        return (f"\n### This is my file summary: {name} (a table)\n"
                f"{res.get('text', '').rstrip()}" + (f"\n{note}" if note else ""))

    # ------------------------------------------------------------------
    # Project file sync
    # ------------------------------------------------------------------
    # Subbots whose site has project file storage set this True and override
    # the four _project_* methods below.
    SUPPORTS_PROJECT_FILES: bool = False

    # A sync where no local file is new or changed: True = still open the project and
    # re-upload "unchanged" files that are no longer in it (deleted by hand on the site);
    # False = skip the browser and trust the hash manifest. Set per class or per bot.
    VERIFY_UNCHANGED_REMOTE: bool = True

    # Folder/file names (exact or fnmatch globs) that sync_project_files skips
    # by default, at any depth: SEARCH_SKIP_DIRS plus the build output, caches
    # and IDE folders of every agent's language. Sync-only: the agents and
    # search_local_files keep using their own SKIP_DIRS / SEARCH_SKIP_DIRS.
    SYNC_SKIP_NAMES: frozenset[str] = frozenset(ReplyProtocol.SEARCH_SKIP_DIRS | {
        ".idea", ".vscode", ".vs", ".DS_Store", ".cache", "*.pyc",
        "build", "dist", "out", "coverage",                    # generic / JS / C++
        "cmake-build-*",                                       # C++ (CLion)
        "bin", "obj", ".nuget",                                # C#
        "target", ".gradle", ".mvn",                           # Java
        "vendor",                                              # Go
        ".lake",                                               # Lean
        ".history",                                            # VS Code Local History
    })

    # Root-relative paths (gitignore syntax) that sync_project_files skips by
    # default. Unlike the names above, these match only where given:
    # "/history/" is <root>/history, not a/history.
    SYNC_SKIP_PATHS: tuple[str, ...] = ("/history/",)

    @staticmethod
    def remote_name(rel_path: str) -> str:
        """Inputs: rel_path (str). Output: str - flat remote name ('./aa/bb/c.txt' -> 'aa__bb__c.txt')."""
        p = rel_path.replace("\\", "/")
        while p.startswith("./"):
            p = p[2:]
        return p.lstrip("/").replace("/", "__")

    @staticmethod
    def _sha256(path: Path) -> str:
        """Inputs: path (Path). Output: str - hex SHA-256 of the file's bytes."""
        return hashlib.sha256(path.read_bytes()).hexdigest()

    @staticmethod
    def _upload_payload(items) -> list[dict]:
        """
        Inputs: items - (remote_name, local_path) pairs.
        Output: list[dict] - Playwright file payloads {"name", "mimeType", "buffer"}:
        the file's bytes under its flat remote name, the MIME type guessed from the
        name (text/plain when unknown).
        """
        return [{"name": n,
                 "mimeType": mimetypes.guess_type(n)[0] or "text/plain",
                 "buffer": Path(p).read_bytes()}
                for n, p in items]

    async def sync_project_files(
        self,
        rel_paths: list[str],
        root: str | Path = ".",
        project_url: str | None = None,
        force: bool = False,
        dry_run: bool = False,
        del_other_files_in_repo: bool = False,
        exclude: Iterable[str] | None = None,
        skip_paths: Iterable[str] | None = None,
    ) -> dict[str, list[str]]:
        """
        Inputs: rel_paths (list[str]) - files relative to root; root (str|Path);
        project_url (str|None) - project page (None = current page);
        force (bool) - re-upload even if unchanged; dry_run (bool) - report only,
        no browser action; del_other_files_in_repo (bool) - also delete every
        project file that is not one of the selected local files (makes the
        project mirror the selection; refused if nothing was selected);
        exclude (Iterable[str]|None) - folder and file names never synced, at
        any depth, exact or fnmatch globs ("*.pyc"); None = SYNC_SKIP_NAMES
        (SEARCH_SKIP_DIRS + build/bin/obj/target/dist/... of every language).
        Pass e.g. ChatSession.SYNC_SKIP_NAMES | {"secrets.json"} to add to it,
        or [] to exclude nothing;
        skip_paths (Iterable[str]|None) - root-relative gitignore-style paths
        never synced; None = SYNC_SKIP_PATHS ("/history/"), () = none.
        Excluded files count as not selected, so with
        del_other_files_in_repo their remote copies are deleted.
        Output: {"updated": [...], "unchanged": [...], "missing": [...]}, plus
        "skipped" when this bot has no project storage, "unsupported" for
        extensions the site does not take, "upload_failed" for files not
        listed after the upload (these are also in "missing"), and with
        del_other_files_in_repo "deleted" / "delete_failed" (remote names).
        Replaces each new or changed file in the AI project storage (delete old,
        upload new) and records its hash so later runs skip unchanged files.
        Side effect: meta.json gets pipeline "sync", "status" and, on failure,
        "error" (any skipped/missing/undeleted file, or the exception), plus
        "sync_result". Exceptions are recorded, then re-raised.
        """
        exclude = self.SYNC_SKIP_NAMES if exclude is None else set(exclude)
        skip_paths = self.SYNC_SKIP_PATHS if skip_paths is None else tuple(skip_paths)
        extra = {"project_url": project_url, "dry_run": dry_run,
                 "del_other_files_in_repo": del_other_files_in_repo,
                 "exclude": sorted(exclude), "skip_paths": list(skip_paths)}
        try:
            result = await self._sync_project_files(rel_paths, root, project_url,
                                                    force, dry_run,
                                                    del_other_files_in_repo,
                                                    exclude, skip_paths)
        except BaseException as e:
            self.record_run_result("sync", False, self.describe_error(e), **extra)
            raise

        problems = []
        if result.get("skipped"):
            problems.append(f"{self.__class__.__name__} has no project file storage; "
                            f"skipped {len(result['skipped'])} file(s).")
        failed = result.get("upload_failed", [])
        local_missing = [r for r in result["missing"] if r not in failed]
        if local_missing:
            problems.append("Not found locally (or pattern matched nothing): "
                            + ", ".join(local_missing))
        if failed:
            problems.append("Uploaded but not listed in the project afterwards: "
                            + ", ".join(failed))
        if result.get("delete_failed"):
            problems.append("Still in the project after delete: "
                            + ", ".join(result["delete_failed"]))

        self.record_run_result("sync", not problems, "\n".join(problems) or None,
                               sync_result=result, **extra)
        return result

    async def _sync_project_files(
        self,
        rel_paths: list[str],
        root: str | Path,
        project_url: str | None,
        force: bool,
        dry_run: bool,
        del_other_files_in_repo: bool = False,
        exclude: Iterable[str] | None = None,
        skip_paths: Iterable[str] = (),
    ) -> dict[str, list[str]]:
        """
        Inputs/Output: as sync_project_files (which wraps this and logs the
        status); skip_paths (Iterable[str]) - root-relative gitignore-style
        paths removed from the selection after every pattern (applied as
        "!<path>"). The hash manifest lives in log/project_sync/<bot>.json, shared
        by all sessions, so unchanged files are skipped across runs.
        Raises RuntimeError if del_other_files_in_repo is set but no local file
        was selected (that would empty the whole project).
        """
        if not self.SUPPORTS_PROJECT_FILES:
            print(f"[Sync] {self.__class__.__name__} has no project file storage; skipping.")
            return {"updated": [], "unchanged": [], "missing": [], "skipped": list(rel_paths)}

        root = Path(root).resolve()
        rel_paths, unmatched = self.expand_patterns(
            [*rel_paths, *(f"!{p}" for p in skip_paths)], root, exclude)
        mfile = self.log_root / "project_sync" / f"{self.__class__.__name__}.json"
        try:
            manifest = json.loads(mfile.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            manifest = {}
        key = project_url or "current"
        saved: dict[str, str] = manifest.get(key, {})

        todo, result = [], {"updated": [], "unchanged": [], "missing": list(unmatched)}
        keep: set[str] = set()                   # remote names of the selected local files

        for rel in rel_paths:
            path = (root / rel).resolve()

            if not path.is_file() or root not in path.parents:
                result["missing"].append(rel)
                continue
            keep.add(self.remote_name(rel))
            if self.PROJECT_FILE_EXTS and path.suffix.lower() not in self.PROJECT_FILE_EXTS:
                result.setdefault("unsupported", []).append(rel)
                continue

            name, digest = self.remote_name(rel), self._sha256(path)
            if not force and saved.get(name) == digest:
                result["unchanged"].append(rel)
            else:
                todo.append((rel, name, path, digest))

        if del_other_files_in_repo and not keep:
            raise RuntimeError(
                "[Sync] del_other_files_in_repo refused: no local file was selected, "
                "so every project file would be deleted."
            )

        if dry_run:
            result["updated"] = [rel for rel, *_ in todo]    # would be updated
            if del_other_files_in_repo:
                print("[Sync] dry run: the remote list is not read, so files that "
                      "del_other_files_in_repo would delete are not shown.")
            print(f"[Sync] dry run: {result}")
            return result

        if todo or del_other_files_in_repo or (self.VERIFY_UNCHANGED_REMOTE
                                               and result["unchanged"]):
            self.ensure_running()

            await self._open_project_files(project_url)
            remote_names = await self._list_project_files()
            remote = set(remote_names)

            # "Unchanged" by the manifest but no longer in the project (deleted by
            # hand on the site): upload them again.
            gone = [rel for rel in result["unchanged"] if self.remote_name(rel) not in remote]
            for rel in gone:
                print(f"[Sync] {rel}: unchanged locally but missing in the project; re-uploading.")
                path = (root / rel).resolve()
                todo.append((rel, self.remote_name(rel), path, self._sha256(path)))
            result["unchanged"] = [r for r in result["unchanged"] if r not in gone]

            extras: list[str] = []
            if del_other_files_in_repo:
                extras = sorted(n for n in remote if n not in keep)
                for name in extras:
                    print(f"[Sync] Deleting file not in the selection: {name}")
                    await self._delete_project_file(name)
                    saved.pop(name, None)
                result["deleted"] = extras

            for _, name, _, _ in todo:                       # sites don't overwrite
                if name in remote:
                    await self._delete_project_file(name)

            if todo:
                await self._upload_project_files([(n, p) for _, n, p, _ in todo])

            remote = set(await self._list_project_files())   # verify
            for rel, name, _, digest in todo:
                if name in remote:
                    saved[name] = digest
                    result["updated"].append(rel)
                else:
                    result["missing"].append(rel)
                    result.setdefault("upload_failed", []).append(rel)

            still = [n for n in extras if n in remote]
            if still:
                result["delete_failed"] = still
                result["deleted"] = [n for n in extras if n not in remote]

            manifest[key] = saved
            mfile.parent.mkdir(parents=True, exist_ok=True)
            mfile.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        print(f"[Sync] {result}")
        return result

    def expand_patterns(
        self, patterns: list[str], root: str | Path,
        exclude: Iterable[str] | None = None,
    ) -> tuple[list[str], list[str]]:
        """
        Inputs: patterns (list[str]) - evaluated in order:
          'dir/'            every file under dir (any depth)
          '*.py', '**/x.py' gitignore-style globs ('/x.py' anchors to root)
          're:<regex>'      regex searched in the posix path relative to root
          '!<pattern>'      removes earlier matches (works with all of the above)
          'a/b.py'          a literal file
        root (str|Path) - folder the patterns are relative to;
        exclude (Iterable[str]|None) - folder/file names (exact or fnmatch
        globs) never searched or returned; None = SEARCH_SKIP_DIRS.
        Output: (rel_paths, unmatched) - sorted-by-pattern-order unique relative
        paths, and the positive patterns that matched nothing.
        Excluded folders are not entered; excluded file names are dropped.
        """
        root = Path(root).resolve()
        skip = tuple(self.SEARCH_SKIP_DIRS if exclude is None else exclude)

        def excluded(name: str) -> bool:
            """Inputs: name (str) - one folder or file name. Output: bool - matches skip."""
            return any(name == p or fnmatch.fnmatchcase(name, p) for p in skip)

        all_files = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not excluded(d)]
            for fname in filenames:
                if excluded(fname):
                    continue
                all_files.append((Path(dirpath) / fname).relative_to(root).as_posix())
        all_files.sort()

        selected: dict[str, None] = {}          # ordered set
        unmatched: list[str] = []
        for pat in patterns:
            negate = pat.startswith("!")
            body = (pat[1:] if negate else pat).replace("\\", "/")
            if body.startswith("re:"):
                rx = re.compile(body[3:])
                hits = [f for f in all_files if rx.search(f)]
            else:
                while body.startswith("./"):
                    body = body[2:]
                spec = pathspec.PathSpec.from_lines("gitwildmatch", [body])
                hits = [f for f in all_files if spec.match_file(f)]

            if negate:
                for f in hits:
                    selected.pop(f, None)
            else:
                if not hits:
                    unmatched.append(pat)
                for f in hits:
                    selected[f] = None
        return list(selected), unmatched

    # Site-specific realizations: override in subbots that set SUPPORTS_PROJECT_FILES.
    async def _open_project_files(self, project_url: str | None) -> None:
        """Inputs: project_url (str|None). Output: None. Leave the page on the project's file list."""
        raise NotImplementedError

    async def _list_project_files(self) -> list[str]:
        """Inputs: none. Output: list[str] - filenames currently in the project."""
        raise NotImplementedError

    async def _delete_project_file(self, name: str) -> None:
        """Inputs: name (str). Output: None. Remove one file from the project."""
        raise NotImplementedError

    async def _upload_project_files(self, items: list[tuple[str, Path]]) -> None:
        """Inputs: items - (remote_name, local_path) pairs. Output: None."""
        raise NotImplementedError

    # Installed in every page before the site's own scripts (init script): keeps a copy
    # of whatever the page puts on the clipboard in window.__pyClip - through
    # navigator.clipboard.writeText / write, or a copy event (execCommand('copy')) - so
    # the text of a Copy button is read from the page itself (read_clipboard), with no
    # need for the system clipboard: it works in a background tab or a covered window,
    # and text you copy yourself meanwhile cannot get mixed in. A clipboard write the
    # browser refuses (no focus) no longer fails on the page either.
    # Nothing is ever read from, or cleared on, the system clipboard: readText() returns
    # this tab's own copy, writeText('') (the sessions' "clear before copying") only
    # clears it, and the page's writes reach the system clipboard only with
    # CLIPBOARD_TO_SYSTEM - so sessions running at the same time (and you) never see
    # each other's copies. (A copy through execCommand still goes to the system
    # clipboard when the window has focus; it is never read back from there.)
    # document.execCommand('copy') is wrapped too: in a page without focus Chrome refuses
    # it WITHOUT firing a copy event, so the selection it would copy is saved first.
    # window.__pyClipCalls counts the copies seen (clipboard_debug, for the log).
    CLIPBOARD_CAPTURE_JS = r"""
        (() => {
        const TO_SYSTEM = __PY_CLIP_TO_SYSTEM__;
        if (window.__pyClipHooked) return;
        window.__pyClipHooked = true;
        window.__pyClip = null;
        window.__pyClipCalls = 0;
        const save = (t) => {
            try { window.__pyClip = String(t); window.__pyClipCalls += 1; } catch (e) {}
        };
        const cb = navigator.clipboard;
        if (cb) {
            const writeText = cb.writeText ? cb.writeText.bind(cb) : null;
            cb.writeText = function (t) {
                if (t === '' || t === null || t === undefined) {   // the sessions' "clear"
                    window.__pyClip = null;
                    return Promise.resolve();
                }
                save(t);
                return (TO_SYSTEM && writeText) ? writeText(t).catch(() => {})
                                                : Promise.resolve();
            };
            // This tab's own copy, never the system clipboard (shared by every session).
            cb.readText = function () { return Promise.resolve(window.__pyClip || ''); };
            const write = cb.write ? cb.write.bind(cb) : null;
            cb.write = async function (items) {
                try {
                    for (const it of items || []) {
                        if (it.types && it.types.includes('text/plain')) {
                            save(await (await it.getType('text/plain')).text());
                            break;
                        }
                    }
                } catch (e) {}
                return (TO_SYSTEM && write) ? write(items).catch(() => {}) : undefined;
            };
        }
        const exec = document.execCommand ? document.execCommand.bind(document) : null;
        if (exec) {
            document.execCommand = function (cmd, ...rest) {
                if (String(cmd).toLowerCase() === 'copy') {
                    try {
                        const a = document.activeElement;
                        let s = '';
                        if (a && typeof a.value === 'string' && a.selectionEnd > a.selectionStart)
                            s = a.value.slice(a.selectionStart, a.selectionEnd);
                        if (!s) s = String(document.getSelection() || '');
                        if (s) save(s);
                    } catch (e) {}
                }
                return exec(cmd, ...rest);
            };
        }
        // Bubble phase on window: runs after the page's own copy handlers set the data.
        window.addEventListener('copy', (e) => {
            try {
                const d = e.clipboardData && e.clipboardData.getData('text/plain');
                if (d) save(d);
                else {
                    const s = String(document.getSelection() || '');
                    if (s) save(s);
                }
            } catch (err) {}
        });
        })();
        """

    async def read_clipboard(self) -> str:
        """
        Inputs: none.
        Output: str - the text this tab last put on the clipboard (window.__pyClip, see
        CLIPBOARD_CAPTURE_JS); "" when it has none or the page cannot be read. The
        system clipboard is never read: it is shared by every session and by you.
        Never raises. copy_with_button reads a Copy button's text with it.
        """
        try:
            return await self.page.evaluate("() => window.__pyClip || ''") or ""
        except Exception:
            return ""

    # True = the page's clipboard writes (a site's Copy button) also reach the system
    # clipboard, as in a normal browser; False (default) = they stay in the tab, so a
    # bot never overwrites what you copied, and parallel sessions never mix.
    CLIPBOARD_TO_SYSTEM = False

    def _clipboard_capture_js(self) -> str:
        """
        Inputs: none.
        Output: str - CLIPBOARD_CAPTURE_JS with CLIPBOARD_TO_SYSTEM filled in.
        """
        return self.CLIPBOARD_CAPTURE_JS.replace(
            "__PY_CLIP_TO_SYSTEM__", "true" if self.CLIPBOARD_TO_SYSTEM else "false")

    async def clipboard_debug(self) -> str:
        """
        Inputs: none.
        Output: str - for the log when a copy came back empty: whether the copy capture
        is installed in the page, how many copies it saw, whether the page thinks it
        has focus and is visible. Never raises.
        """
        try:
            return await self.page.evaluate(
                "() => JSON.stringify({hooked: !!window.__pyClipHooked, "
                "copies_seen: window.__pyClipCalls || 0, hasFocus: document.hasFocus(), "
                "visibility: document.visibilityState})")
        except Exception as e:
            return f"(page unreadable: {e})"

    # (element) -> str: Markdown rebuilt from a rendered reply - headings, paragraphs,
    # lists, quotes, tables, inline code / bold / links, and every code block as a
    # fenced block (a longer fence when the code itself holds ```). Code blocks are
    # <pre> or ChatGPT's [data-markdown-copy="code-block"] / [data-code-block] boxes
    # (their <code> text; the language from a "language-x" class or the box's label,
    # "Plain text" = none); anything marked data-markdown-copy="exclude" (labels,
    # buttons) is skipped, the same rule ChatGPT's own Copy uses.
    DOM_MARKDOWN_JS = r"""
        (root) => {
        const out = [];
        const fence = (code) => { let f = '```'; while (code.includes(f)) f += '`'; return f; };
        const inline = (n) => {
            let s = '';
            for (const c of n.childNodes) {
                if (c.nodeType === 3) { s += c.textContent; continue; }
                if (c.nodeType !== 1) continue;
                if (c.matches('[data-markdown-copy="exclude"]')) continue;
                const t = c.tagName;
                if (t === 'CODE') s += '`' + c.textContent + '`';
                else if (t === 'STRONG' || t === 'B') s += '**' + inline(c) + '**';
                else if (t === 'EM' || t === 'I') s += '*' + inline(c) + '*';
                else if (t === 'A') s += '[' + inline(c) + '](' + (c.getAttribute('href') || '') + ')';
                else if (t === 'BR') s += '\n';
                else if (t === 'BUTTON' || t === 'SVG') continue;
                else s += inline(c);
            }
            return s;
        };
        const codeBlock = (c) => {
            const code_el = c.querySelector('code');
            const src = c.querySelector('[data-code-block-source]');
            const code = (code_el ? code_el.textContent : (src || c).innerText).replace(/\n$/, '');
            let lang = '';
            const m = ((code_el && code_el.className) || '').match(/language-([\w+#.-]+)/);
            if (m) lang = m[1];
            else {
                const label = c.querySelector('[data-markdown-copy="exclude"] .truncate');
                const name = label ? label.textContent.trim() : '';
                if (name && !/^plain ?text$/i.test(name)) lang = name.toLowerCase().replace(/\s+/g, '');
            }
            const f = fence(code);
            out.push(f + lang, code, f, '');
        };
        const block = (n, indent) => {
            for (const c of n.children) {
                const t = c.tagName;
                if (c.matches('[data-markdown-copy="exclude"]')) continue;
                if (c.matches('[data-markdown-copy="code-block"], [data-code-block]')) { codeBlock(c); continue; }
                if (/^H[1-6]$/.test(t)) out.push('#'.repeat(+t[1]) + ' ' + inline(c).trim(), '');
                else if (t === 'P') out.push(indent + inline(c).trim(), '');
                else if (t === 'PRE') codeBlock(c);
                else if (t === 'UL' || t === 'OL') {
                    let i = Number(c.getAttribute('start') || 1);
                    for (const li of c.children) {
                        const own = [...li.childNodes].filter(x => !(x.nodeType === 1 &&
                            /^(UL|OL|PRE)$/.test(x.tagName)));
                        const tmp = document.createElement('div');
                        own.forEach(x => tmp.appendChild(x.cloneNode(true)));
                        out.push(indent + (t === 'OL' ? (i++) + '. ' : '- ') + inline(tmp).trim());
                        for (const sub of li.children)
                            if (/^(UL|OL|PRE)$/.test(sub.tagName)) {
                                const wrap = document.createElement('div');
                                wrap.appendChild(sub.cloneNode(true));
                                block(wrap, indent + '   ');
                            }
                    }
                    out.push('');
                } else if (t === 'BLOCKQUOTE') {
                    out.push('> ' + inline(c).trim().replace(/\n/g, '\n> '), '');
                } else if (t === 'TABLE') {
                    const rows = [...c.querySelectorAll('tr')].map(
                        r => [...r.children].map(td => inline(td).trim().replace(/\|/g, '\\|')));
                    if (rows.length) {
                        out.push('| ' + rows[0].join(' | ') + ' |',
                                 '| ' + rows[0].map(() => '---').join(' | ') + ' |');
                        rows.slice(1).forEach(r => out.push('| ' + r.join(' | ') + ' |'));
                        out.push('');
                    }
                } else if (t === 'HR') out.push('---', '');
                else if (t === 'BUTTON') continue;
                else block(c, indent);
            }
        };
        block(root, '');
        return out.join('\n').replace(/\n{3,}/g, '\n\n').trim();
        }
        """

    async def dom_markdown(self, locator) -> str:
        """
        Inputs: locator (Locator) - the rendered reply (its Markdown body).
        Output: str - the reply as Markdown rebuilt from the page (DOM_MARKDOWN_JS):
        code blocks come back fenced, so the reply protocol's code windows survive.
        "" when it cannot be read. Never raises.
        """
        try:
            return (await locator.evaluate(self.DOM_MARKDOWN_JS, timeout=10000)) or ""
        except Exception as e:
            print(f"[Copy] Could not rebuild the reply from the page: {e}")
            return ""

    async def click_unfocused(self, locator, timeout_ms: int = 5000) -> bool:
        """
        Inputs: locator (Locator) - a button / link / menu item; timeout_ms (int) - most
        time for the forced click.
        Output: bool - True when the element was clicked. A click that needs neither
        focus nor a drawing tab, so it works while the window is in the background,
        covered or the tab is not shown: first a forced click (click(force=True) - a
        real mouse click, without Playwright's visible / stable / enabled checks, which
        wait for frames a background tab may not draw), else the element's own
        el.click() in the page (a click event the site's handlers get, with no layout
        needed at all). False when both fail. Never raises.
        """
        try:
            await locator.click(force=True, timeout=timeout_ms)
            return True
        except Exception as e:
            first = e
        try:
            await locator.evaluate("el => el.click()", timeout=timeout_ms)
            return True
        except Exception as e:
            print(f"[Click] Could not click ({type(first).__name__}; then {type(e).__name__}).")
            return False

    async def _install_pause_hotkeys(self) -> None:
        """
        Inputs: none.
        Output: None. Registers the pause hotkeys for all future page loads
        (init script) and for the page that is already open.
        """
        try:
            await self.context.add_init_script(self.PAUSE_HOTKEYS_JS)
            await self.page.evaluate(self.PAUSE_HOTKEYS_JS)
        except Exception as e:
            print(f"[Pause] Could not install hotkeys: {e}")
        try:                       # the Copy-button capture (CLIPBOARD_CAPTURE_JS)
            await self.context.add_init_script(self._clipboard_capture_js())
            await self.page.evaluate(self._clipboard_capture_js())
        except Exception as e:
            print(f"[Copy] Could not install the clipboard capture: {e}")

    PAUSE_SOUND_FILE = Path("media/sound/pause_se.wav")
    def _play_alert_sound(self) -> None:
        """
        Inputs: none.
        Output: None. Plays PAUSE_SOUND_FILE without blocking (never raises).
        Falls back to the terminal bell if the file is missing or playback
        fails. Disabled with self.pause_sound = False.
        """
        if not self.pause_sound:
            return

        try:
            from playsound3 import playsound
            if not self.PAUSE_SOUND_FILE.is_file():
                raise FileNotFoundError(self.PAUSE_SOUND_FILE)
            playsound(str(self.PAUSE_SOUND_FILE.resolve()), block=False)
        except Exception as e:
            print(f"[Pause] Could not play {self.PAUSE_SOUND_FILE} ({e}).")
            print("\a", end="", flush=True)
    def request_pause_before_next_send(self, reason: str = "requested") -> None:
        """
        Inputs: reason (str) - shown on the page badge and in the console.
        Output: None. Makes the next send_prompt pause before clicking Send
        (one-shot), exactly like an armed Shift+P.
        """
        self._pending_pause_reason = reason or "requested"

    async def _manual_pause_armed(self) -> bool:
        """
        Inputs: none.
        Output: bool - True if the person armed a pause with Shift+P
        (manual_pause_before_next_send). False if the page can't be read.
        """
        try:
            return bool(await self.page.evaluate("() => !!window.__pyPauseArmed"))
        except Exception:
            return False

    async def pause_before_next_send(self, composer=None) -> bool:
        """
        Inputs: composer - optional Playwright locator to focus so the user can edit.
        Output: bool - True if a pause happened. Pauses when Shift+P is armed OR
        request_pause_before_next_send() was called (e.g. after an external
        action). Plays the alert sound, shows the badge, then blocks until the
        user presses Ctrl+P; the composer text is left as edited. Call after the
        prompt is filled, before clicking Send.
        """
        self.ensure_running()
        try:
            manual = await self._manual_pause_armed()
            reason = self._pending_pause_reason
            if not manual and not reason:
                return False

            self._pending_pause_reason = None
            label = reason or "manual, Shift+P"

            await self.page.evaluate(
                "(msg) => { window.__pyPauseReason = msg; "
                "window.__pyPaused = true; window.__pyRefreshBadge(); }",
                label,
            )
            print(f"[Pause] Paused before send ({label}). Edit the prompt, then press Ctrl+P.")
            self._play_alert_sound()

            if composer is not None:
                try:
                    await composer.focus()
                except Exception:
                    pass

            await self.page.wait_for_function(
                "() => !window.__pyPaused", timeout=0, polling=300
            )
            print("[Pause] Resumed.")
            return True
        except Exception as e:
            print(f"[Pause] Pause interrupted ({e}); continuing.")
            return False

    # ------------------------------------------------------------------
    # External action overlay
    # ------------------------------------------------------------------

    async def wait_for_external_action(self, problem: str, action: str) -> bool:
        """
        Inputs: problem (str), action (str) - from the LLM's reply.
        Output: bool - True when the person confirms the action is done, False
        when they skip it. While it waits, self.pending_external holds the request
        (problem, action, since = time.time()), so the GUI can show a notice in the
        run's panel next to the box in the browser page; cleared however it ends.
        """
        import time as _time
        self.pending_external = {"problem": problem, "action": action,
                                 "since": _time.time()}
        try:
            return await self._ask_external_action(problem, action)
        finally:
            self.pending_external = None

    async def _ask_external_action(self, problem: str, action: str) -> bool:
        """
        Inputs: problem (str), action (str) - from the LLM's reply.
        Output: bool - True when the person confirms the action is done, False
        when they skip it. Shows a Done/Skip box in the browser, or falls back
        to a console prompt when there is no usable page.
        """
        print(
            "\n[Pipeline] External action needed\n"
            f"  Problem: {problem}\n"
            f"  Action:  {action}"
        )

        if self.page and not self.page.is_closed():
            try:
                await self.page.evaluate(
                    """
                    ({problem, action}) => {
                        const old = document.getElementById('py-external-overlay');
                        if (old) old.remove();

                        window.__pyExternalResult = null;

                        const box = document.createElement('div');
                        box.id = 'py-external-overlay';
                        box.style.cssText =
                            'position:fixed;top:56px;right:12px;' +
                            'width:340px;max-height:70vh;overflow:auto;' +
                            'padding:14px 16px;background:#fff8e1;' +
                            'color:#222;border:2px solid #f5a623;' +
                            'border-radius:10px;z-index:999999;' +
                            'font:13px/1.4 system-ui,sans-serif;' +
                            'box-shadow:0 4px 16px rgba(0,0,0,0.35);';

                        const title = document.createElement('div');
                        title.textContent = 'External action needed';
                        title.style.cssText = 'font-weight:700;font-size:15px;margin-bottom:8px;';

                        const add = (label, text) => {
                            const p = document.createElement('div');
                            p.style.marginBottom = '8px';
                            const b = document.createElement('b');
                            b.textContent = label + ' ';
                            const s = document.createElement('span');
                            s.textContent = text;
                            s.style.whiteSpace = 'pre-wrap';
                            p.append(b, s);
                            return p;
                        };

                        const row = document.createElement('div');
                        row.style.cssText = 'display:flex;gap:8px;margin-top:10px;';

                        const mk = (label, value, bg) => {
                            const btn = document.createElement('button');
                            btn.textContent = label;
                            btn.style.cssText =
                                'flex:1;padding:6px 10px;border:0;' +
                                'border-radius:6px;cursor:pointer;' +
                                'color:#fff;background:' + bg + ';';
                            btn.onclick = () => {
                                window.__pyExternalResult = value;
                                box.remove();
                            };
                            return btn;
                        };

                        row.append(
                            mk('Done - continue', 'done', '#2e7d32'),
                            mk('Skip - stop', 'skip', '#757575'),
                        );

                        box.append(title, add('Problem:', problem), add('Action:', action), row);
                        document.body.appendChild(box);
                    }
                    """,
                    {"problem": problem, "action": action},
                )

                await self.update_overlay("Waiting: external action needed (see box)")

                handle = await self.page.wait_for_function(
                    "() => window.__pyExternalResult",
                    timeout=0,
                    polling=500,
                )
                result = await handle.json_value()

                await self.update_overlay("External action handled.")
                if result == "done":
                    self.request_pause_before_next_send("external action done")
                return result == "done"

            except Exception as e:
                print(f"[Pipeline] Browser prompt unavailable ({e}); using the console.")

        answer = await asyncio.to_thread(
            input,
            "Press Enter when the action is done (type 'skip' to stop): ",
        )
        done = answer.strip().lower() != "skip"
        if done:
            self.request_pause_before_next_send("external action done")
        return done

    OVERLAY_OK = "#00ff66"      # status overlay text: working / succeeded
    OVERLAY_FAIL = "#ff5252"    # status overlay text: the run failed or was stopped
    OVERLAY_WAIT = "#ffb74d"    # status overlay text: waiting for the person (log in, ...)

    async def update_overlay(self, status_msg: str, color: str | None = None):
        """
        Inputs: status_msg (str); color (str|None) - CSS text color, default
        OVERLAY_OK (so a new run's status turns green again after a red result).
        Output: None. Injects/updates a status overlay on the provider page.
        """
        if not self.page or self.page.is_closed():
            return

        try:
            await self.page.evaluate(
                """
                ({status_msg, color}) => {
                    let overlay = document.getElementById('py-status-overlay');

                    if (!overlay) {
                        overlay = document.createElement('div');
                        overlay.id = 'py-status-overlay';

                        overlay.style.position = 'fixed';
                        overlay.style.top = '12px';
                        overlay.style.right = '12px';
                        overlay.style.padding = '8px 14px';
                        overlay.style.background = 'rgba(0, 0, 0, 0.85)';
                        overlay.style.color = '#00ff66';
                        overlay.style.borderRadius = '8px';
                        overlay.style.zIndex = '999999';
                        overlay.style.fontFamily = 'monospace';
                        overlay.style.fontSize = '12px';
                        overlay.style.boxShadow = '0 2px 10px rgba(0,0,0,0.3)';

                        document.body.appendChild(overlay);
                    }

                    overlay.style.color = color;
                    overlay.innerText = status_msg;
                }
                """,
                {"status_msg": status_msg, "color": color or self.OVERLAY_OK},
            )
        except Exception:
            pass

    def ensure_running(self):
        """
        Inputs: none.
        Output: None. Raises RuntimeError if the browser session is unusable.
        """
        if not self.running:
            raise RuntimeError("LLM browser session is not running.")
        if not self.page:
            raise RuntimeError("LLM browser page has not been initialized.")
        if self.page.is_closed():
            raise RuntimeError("LLM browser page is closed.")

    async def _wait_for_agent_done(self) -> None:
        """
        Inputs: none.
        Output: None. Waits until generation finished (_generating) and the composer
        is usable again; raises RuntimeError after 120s.
        """
        self.ensure_running()
        print("[System] Waiting for agent to finish...")

        timeout, interval, elapsed = 120, 0.5, 0
        while elapsed < timeout:
            try:
                composer = await self.get_composer()
                composer_ready = (
                    await composer.is_visible() and await composer.is_editable()
                )
                if composer_ready and not await self._generating():
                    print("[System] Agent finished.")
                    return
            except Exception:
                pass

            await asyncio.sleep(interval)
            elapsed += interval

        raise RuntimeError("Timed out waiting for the agent to finish.")

    async def stop(self):
        """
        Inputs: none.
        Output: None. Cleans up browser resources. When another session still works in
        the same Chrome (_release_chrome), only this session's own tab is closed and the
        connection dropped - the Chrome and the other session's tab stay; the last
        session to stop closes the browser and ends the Chrome process it started
        (terminate, then kill after 5 s). A log folder this session never wrote to is
        removed.
        """
        print("[System] Cleaning up and shutting down LLM browser...")

        self.running = False
        self.initialized = False

        shared = self._release_chrome()
        if not shared and self.chrome_process and self.browser is not None:
            # Last session of THIS process, but another process (or you) may still work
            # in the Chrome it started: then keep it running, close only our own tab.
            if self._site_tabs(exclude=self.page) > 0:
                print(f"[System] Other {self.HOST} tabs are still open in this Chrome; "
                      "leaving it running and closing only this session's tab.")
                self.chrome_process = None
                shared = True
        if shared:                             # shared: close only our own tab
            try:
                if self.page is not None and not self.page.is_closed():
                    await asyncio.wait_for(self.page.close(), timeout=10)
            except Exception:
                pass
            self.browser = None

        if self.browser:
            try:
                await self.browser.close()
            except Exception:
                pass
            self.browser = None

        if self.playwright:
            try:
                await self.playwright.stop()
            except Exception:
                pass
            self.playwright = None

        if self.chrome_process:                # only a Chrome this session started
            try:
                self.chrome_process.terminate()
                self.chrome_process.wait(timeout=5)
            except Exception:
                try:
                    self.chrome_process.kill()
                except Exception:
                    pass
            self.chrome_process = None

        self.context = None
        self.page = None
        try:                                   # reserved but never used (_reserve_session_dir)
            Path(self.session_dir).rmdir()
        except OSError:
            pass                               # holds files (or is already gone): kept
