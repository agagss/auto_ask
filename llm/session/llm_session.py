import asyncio
from abc import ABC, abstractmethod
from pathlib import Path
import json
from datetime import datetime
import hashlib
import traceback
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
from local.file_history import FileHistory
from local.task_checklist import DONE, parse_checklist, split_checklist
from local import file_outline, table_helper
from llm.protocols.protocol_mixin import (BASE_AGENT_PROMPT, COMBINED_MARK, SKILL_SETUP_NOTE,
                                          EMPTY_FOLDER_STRUCTURE, ROUTE_MARK,
                                          ROUTE_QUESTION, ROUTE_QUESTION_FULL)
from agents.python_agent import PythonAgent
from agents.latex_agent import LatexAgent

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
    """
    PROJECT_FILE_EXTS: tuple | None = None   # None = allow everything

    # Milliseconds to wait after opening a saved chat's URL (resume) before checking
    # where the page ended up. A deleted or inaccessible chat is redirected by the
    # site (to its home / new-chat page), sometimes only after the page has loaded
    # (a client-side redirect); checking too early would take the dead chat for a
    # resumed one, so no agent prompt would be sent. Used by _resume_from_url and
    # every session's _resume_chat. Raise it on a slow connection.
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
    ):
        """
        Inputs: headless (bool), agent_skill (str|None), chat_title (str|None),
        max_retries (int, repair attempts), log_dir (str, diff/metadata dir).
        Output: None (configures the instance).
        """
        self.headless = headless

        self.running = True
        self.initialized = False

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

        # Per-session log folder: log/<chat_start_time>/ until the first run() names
        # it after its task: log/<chat_start_time>_<task>/ (_name_session_dir).
        self.chat_start_time = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.log_root = Path(log_dir)
        self.session_dir = self.log_root / self.chat_start_time
        self.log_dir = str(self.session_dir)   # diffs written via log_dir land here too
        # Exchanges logged so far (lines in history.jsonl). Only the count is kept:
        # each exchange is appended to the file once and not held in memory.
        self._history_rounds = 0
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
        # Every version of the files the LLM asks for or changes (log/<time>/file_history/);
        # meta.json "files_given" shows which versions were sent to the chat.
        self.file_history = FileHistory(self.session_dir)
        self._session_named = False            # run() gave the log folder its task name
        self._last_chat_url: str | None = None # chat URL at the last exchange
        # Replies the chat holds (see "Reply rounds"); read from the resume token the
        # first time it is needed while a page is open.
        self._round_idx = 0
        self._round_loaded = False
        self._round_finished = False           # the session called finish_round this send
        self.last_insert_method: str | None = None   # "paste" / "fill()" / "insert_text"
        self._install_chat_logging()


    # ------------------------------------------------------------------
    # Chat-history logging
    # ------------------------------------------------------------------

    @property
    def history_path(self) -> Path:
        """
        Inputs: none.
        Output: Path - log/<chat_start_time>/history.jsonl: one JSON object
        {"round", "ask", "answer"} per line, one line per exchange (JSON Lines).
        """
        return self.session_dir / "history.jsonl"

    @property
    def session_meta_path(self) -> Path:
        """Inputs: none. Output: Path - log/<chat_start_time>/meta.json."""
        return self.session_dir / "meta.json"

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

    def _name_session_dir(self, task: str | None) -> None:
        """
        Inputs: task (str | None) - the run's task.
        Output: None. Once per session (its first run): moves the log folder from
        log/<time>/ to log/<time>_<task>/ (log_folder_name; "_2", "_3" ... added when
        that name is taken) and points session_dir, log_dir and the file history at
        it. Nothing changes when the name stays the same or the folder cannot be
        renamed (the error is printed, never raised).
        """
        if self._session_named:
            return
        self._session_named = True
        name = self.log_folder_name(self.chat_start_time, task)
        old, new = self.session_dir, self.log_root / name
        if new == old:
            return
        n = 2
        while new.exists():
            new, n = self.log_root / f"{name}_{n}", n + 1
        try:
            if old.exists():
                old.rename(new)
        except OSError as e:
            print(f"[Log] Could not rename {old} to {new}: {e}; keeping {old}.")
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
        is counted here (round_idx + 1).
        """
        original_send_prompt = self.send_prompt

        async def logged_send_prompt(prompt_text: str) -> str:
            """Inputs: prompt_text (str). Output: str - the raw answer (also logged)."""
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
        Output: dict - the content of log/<time>/meta.json: session fields
        (start time, title, bot, round_idx, chat URL) plus the pipeline
        state from run_status ("pipeline", "status" - "running" while a run is
        going, then "success"/"fail" - "error" on failure, ...),
        "files_given": {full path: {"<version>": {"status", "hash"}}} for every
        file the LLM asked for (see local/file_history.py), and "chat_delete" (the
        last delete_current_chat result: url, deleted, verified, error, at) once a
        delete was tried.
        The URL is the one seen at the last exchange, so deleting the chat
        afterwards does not overwrite it.
        """
        url = self._last_chat_url
        if url is None and self.page and not self.page.is_closed():
            url = self.page.url

        meta = {
            "chat_start_time": self.chat_start_time,
            "chat_title": self.chat_title,
            "bot": self.__class__.__name__,
            "round_idx": self._round_idx,
            "url": url,
        }
        meta.update(self.run_status)
        given = self.file_history.files_given()
        if given:
            meta["files_given"] = given
        if self.delete_status is not None:
            meta["chat_delete"] = self.delete_status
        return meta

    def _write_session_meta(self) -> None:
        """
        Inputs: none.
        Output: None. Writes log/<time>/meta.json (creating the folder).
        Errors are printed, never raised.
        """
        try:
            self.session_dir.mkdir(parents=True, exist_ok=True)
            self._atomic_write_json(self.session_meta_path, self._session_meta())
        except (OSError, TypeError, ValueError) as e:
            print(f"[Log] Could not write meta.json: {e}")

    def _log_exchange(self, prompt: str, answer: str) -> None:
        """
        Inputs: prompt (str) - text sent; answer (str) - raw reply.
        Output: None. Appends this one exchange, {"round", "ask", "answer"}, as a
        single line to log/<time>/history.jsonl (earlier rounds are neither kept in
        memory nor rewritten), then rewrites log/<time>/meta.json. A crash while
        writing can only cut off this last line. Logging errors are printed, never
        raised.
        """
        self._history_rounds += 1
        entry = {"round": self._history_rounds, "ask": prompt, "answer": answer}

        if self.page and not self.page.is_closed():
            self._last_chat_url = self.page.url

        try:
            self.session_dir.mkdir(parents=True, exist_ok=True)
            with self.history_path.open("a", encoding="utf-8") as f:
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
    # finish_round(index). round_idx is kept in log/<time>/meta.json and in the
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
        clicks a reply's Copy button.
        """
        if self.COPY_SETTLE_SEC > 0:
            print(f"[Round] Copy button of the {what} is there; waiting "
                  f"{self.COPY_SETTLE_SEC:g}s before clicking it.")
            await asyncio.sleep(self.COPY_SETTLE_SEC)
        self.ensure_running()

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

    def _token_path(self) -> Path | None:
        """
        Inputs: none.
        Output: Path | None - log/<chat title>/meta.json (the resume token, the file
        every session's _save_chat_token / _resume_chat uses), or None when the
        session has no chat title.
        """
        return Path("log") / self.chat_title / "meta.json" if self.chat_title else None

    def _read_token(self) -> dict:
        """
        Inputs: none.
        Output: dict - the resume token's content; {} when there is none or it cannot
        be read.
        """
        path = self._token_path()
        if path is None or not path.is_file():
            return {}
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
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(token, indent=4), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            print(f"[Round] Could not save round_idx: {exc}")

    def finish_round(self, index: int) -> None:
        """
        Inputs: index (int) - 0-based index of the reply just read.
        Output: None. round_idx becomes index + 1 and is saved in the resume token
        (log/<time>/meta.json gets it when the exchange is logged right after).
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
        site is still writing a reply).
        """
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
        log/<time>/meta.json, so a run that is killed before it records a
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
        "finished_at", ["error"], **extra} and rewrites log/<time>/meta.json.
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
        raise ValueError(f"unknown agent kind: {kind!r}")

    def _route_prompt(self, task: str, root: Path) -> str:
        """
        Inputs: task (str); root (Path) - the working folder (may not exist yet).
        Output: str - the message that picks the agent, laid out like an agent's task
        prompt: the "### Structure of the target folder" block - EMPTY_FOLDER_STRUCTURE
        ("(nothing - the folder is empty)") when nothing that is not ignored is in the
        folder, else its plain tree - then "### Task", then the question: ROUTE_QUESTION
        when the chat's prompt holds the WHICH FILES rule (ROUTE_MARK; the default
        prompt BASE_AGENT_PROMPT does), else ROUTE_QUESTION_FULL (the whole rule).
        """
        from agents.pipeline_agent import PipelineAgent
        probe = PipelineAgent(self)              # no file types: only the generic helpers
        tree = probe._tree(root, Path("."), probe.ignore_rules) if root.is_dir() else {}
        if tree:
            structure = ("### Structure of the target folder (paths relative to it)\n"
                         + probe._folder_cascade(root, with_outlines=False))
        else:
            structure = EMPTY_FOLDER_STRUCTURE.rstrip("\n")
        ask = ROUTE_QUESTION if ROUTE_MARK in (self.agent_skill or "") else ROUTE_QUESTION_FULL
        return "\n\n".join([structure, f"### Task\n{task.strip()}", ask.strip()])

    async def _route_by_reply(self, task: str, folder_name=None) -> str | None:
        """
        Inputs: task (str); folder_name (str|Path|None) - the working folder (None =
        the current folder).
        Output: str|None - agent kind detected from the extensions of the files
        the LLM says it will create/modify (headers only, no code), for a folder with
        no files of a known type. Starts the session with the default prompt
        (BASE_AGENT_PROMPT, which holds the WHICH FILES rule for this reply) if it is
        not started yet, then sends _route_prompt: the folder's structure ("nothing"
        when it is empty), the task and the question.
        """
        if self.agent_skill is None and not self.initialized:
            self.agent_skill = BASE_AGENT_PROMPT
        await self.initialize()
        root = Path(folder_name or ".").expanduser().resolve()
        reply = await self.send_prompt(self._route_prompt(task, root))
        return self.detect_agent_kind(reply)

    async def run(
        self,
        task: str,
        target_filename: str | Path | None = None,
        folder_name: str | Path | None = None,
        agent: str | None = None,
        output_folder: str | Path | None = None,
        include: Iterable[str] | None = None,
        exclude: Iterable[str] | None = None,
        files: Iterable[str] | None = None,
        **kwargs,
    ) -> bool:
        """
        Inputs: task (str); target_filename (str|Path|None) - main file (relative
        to folder_name, or a full path); folder_name (str|Path|None) - project
        folder (also the chat-title suffix); agent (str|None) - force
        "python"/"csharp"/"lean"/"latex"/"markdown"/"text"/...;
        output_folder (str|Path|None) - Lean only;
        include (Iterable[str]|None) - the Include list (local/ignore_rules.py
        syntax, gitignore style, e.g. "src/", "*.py"): the only files the LLM sees
        in the folder tree, the pasted project files and extra-file requests
        (input files are always sent); None/empty = all; exclude
        (Iterable[str]|None) - the Ignore list
        (local/ignore_rules.py syntax: names / globs at any depth, paths with
        "/" relative to the working folder): those files are never listed,
        scanned, checkpointed or sent when the LLM asks for them; None = the
        agent's SKIP_DIRS (current behaviour); files (Iterable[str]|None) - the
        run's input files, relative to folder_name, any type: every prompt holds
        them in full (code agents and the Markdown/Text agents). Stored on the
        bot as context_include / context_exclude / context_files for this run;
        kwargs - forwarded (max_rounds, extra_prompt, include_source,
        include_cascade, timeout, del_chat_after_finish, resume_url, ...).
        Output: bool - the chosen agent's result. Agent choice: agent=, else the
        extension of target_filename, else the types of the files (kind_for_paths),
        else the extensions in the LLM's reply to a "which files will you create"
        message (_route_by_reply: the folder's structure - "nothing" for an empty
        folder - the task and the question; the rule for that reply is in the default
        prompt, BASE_AGENT_PROMPT). When the chat's protocol is the combined one (COMBINED_MARK in
        agent_skill) the chosen agent's own protocol is not sent again.
        Side effect: the session's first run names its log folder after the task,
        log/<time>_<task>/ (_name_session_dir), before anything is written to it.
        meta.json gets "status": "running" (with "phase") as soon
        as the run starts, updated by the agent as it goes, then "success" /
        "fail" and, on failure, "error". Code agents record their own
        detailed reason; for any other agent (or an error before one starts)
        it is recorded here. With del_chat_after_finish, a chat opened only for
        the routing question is deleted when the run fails before an agent starts
        (the agents delete their own chat in their finally blocks).
        """
        self.run_status = {}
        self._name_session_dir(task)
        self.context_include = list(include) if include else None
        self.context_exclude = None if exclude is None else list(exclude)
        self.context_files = [str(f) for f in files or []]
        kind = None
        chat_opened = False       # the routing question opened (or used) a chat
        agent_started = False     # ag.run() took over: it deletes its chat itself
        try:
            kind = self.normalize_agent_kind(agent)
            if kind is None and target_filename:
                kind = self.agent_kind_for_path(target_filename)
            if kind is None and self.context_files:
                kind = self.kind_for_paths(self.context_files)
            self.record_run_progress(
                kind or "auto", "starting" if kind else "choosing the agent",
                folder=str(folder_name) if folder_name else None,
                target=str(target_filename) if target_filename else None,
            )

            routed = False
            if kind is None:
                chat_opened = True
                kind = await self._route_by_reply(task, folder_name)
                routed = True
                print(f"[Pipeline] Agent chosen from the LLM reply: {kind}")
            if kind is None:
                raise ValueError(
                    "Cannot tell the language: pass agent=... or a target_filename "
                    "with a known extension (.py .cs .csproj .java .js .cpp .go .lean .tex "
                    ".md .txt)."
                )

            ag = self._make_agent(kind)
            # Session already started: give it this agent's protocol now, unless the
            # chat already has the combined one (every language's rules).
            if routed and COMBINED_MARK not in (self.agent_skill or ""):
                self.agent_skill = ag.AGENT_PROMPT
                await self.send_agent_skill(ag.AGENT_PROMPT)
            if kind == "lean":
                kwargs["output_folder"] = output_folder

            agent_started = True
            ok = await ag.run(
                task=task, target_filename=target_filename,
                folder_name=folder_name, **kwargs,
            )
        except BaseException as e:
            if not self.run_finished:            # the agent did not record it
                self.record_run_result(kind or "auto", False, self.describe_error(e))
            if chat_opened and not agent_started and kwargs.get("del_chat_after_finish"):
                await self.delete_current_chat()  # never raises; keeps e as the error
            raise

        if not self.run_finished:                # e.g. LaTeX: no detailed reason
            self.record_run_result(
                kind, bool(ok), None if ok else f"The {kind} pipeline returned False."
            )
        return ok

    # ------------------------------------------------------------------
    # Browser start-up (used by every session's _initialize_provider)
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

    def chrome_command(self, extra_args=()) -> list[str]:
        """
        Inputs: extra_args (iterable[str]) - more Chrome switches. Uses
        self.profile_dir, self.debug_port, self.headless and CHROME_BINARY.
        Output: list[str] - the Chrome command line. Headless adds --headless=new, a
        window size (pages lay out as on a desktop) and the normal user agent.
        """
        args = [
            self.CHROME_BINARY,
            f"--user-data-dir={self.profile_dir}",
            "--remote-debugging-address=127.0.0.1",
            f"--remote-debugging-port={self.debug_port}",
            "--no-first-run",
            "--no-default-browser-check",
            *extra_args,
        ]
        if self.headless:
            args += ["--headless=new", f"--window-size={self.HEADLESS_WINDOW_SIZE}"]
            agent = self.normal_user_agent(self.chrome_major_version(self.CHROME_BINARY))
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
        profile_dir = Path(self.profile_dir)
        profile_dir.mkdir(parents=True, exist_ok=True)
        port = self.debug_port

        if self.port_in_use(port):
            running = await self._connect_cdp(tries=4)
            if running is not None and not self.headless:
                print(f"[{tag}] Reusing the Chrome already open on port {port}.")
                return None, running
            if running is not None:
                print(f"[{tag}] A Chrome window from an earlier run is open on port "
                      f"{port}; closing it so this run can start headless.")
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
        Inputs: context (BrowserContext); host (str) - e.g. "gemini.google.com".
        Output: Page | None - an open tab on that host, else the first tab, else None.
        """
        for page in context.pages:
            if host in page.url:
                return page
        return context.pages[0] if context.pages else None

    @staticmethod
    async def _focus_page(context, page) -> None:
        """
        Inputs: context (BrowserContext); page (Page).
        Output: None. Makes the page act as focused (CDP focus emulation), so the
        clipboard API and focus-dependent UI work without a visible window. Never raises.
        """
        try:
            cdp = await context.new_cdp_session(page)
            await cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
        except Exception:
            pass

    async def emulate_focus(self, context) -> None:
        """
        Inputs: context (BrowserContext) - a CDP-connected Chrome context.
        Output: None. Turns on focus emulation for every open tab and every tab
        opened later (Playwright does this itself only for browsers it launched).
        """
        for page in context.pages:
            await self._focus_page(context, page)
        context.on("page",
                   lambda page: asyncio.ensure_future(self._focus_page(context, page)))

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
        self.playwright = await async_playwright().start()
        try:
            if login:
                args = list(self.CHROME_EXTRA_ARGS)
                args += [a for a in extra_args if a not in args]
                self.chrome_process, self.browser = await self.start_chrome(
                    tag, args)
                self.context = self.browser.contexts[0]
                self.page = (self.pick_page(self.context, host)
                             or await self.context.new_page())
                if self.headless:
                    await self.emulate_focus(self.context)
            else:
                self.browser, self.context = await self.launch_browser()
                self.page = await self.context.new_page()
        except Exception:
            await self.playwright.stop()
            self.playwright = None
            raise

    # ------------------------------------------------------------------
    # Login wait (every session calls _wait_for_login after opening its site)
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
        Inputs: tag (str|None) - log prefix ("ChatGPT"); None = the class name
        without "Session". Uses is_logged_in(), self.headless and
        self.login_wait_sec when a session sets it (else LOGIN_WAIT_SEC).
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
        tag = tag or self.__class__.__name__.removesuffix("Session")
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
    FILL_TIMEOUT_MS = 8000      # fill() normally takes well under a second

    # The prompt first goes in with ONE synthetic paste (PASTE_JS): the editor
    # (ProseMirror, Quill, a React textarea) builds its document from the whole text
    # in a single transaction, which is faster and uses less memory than fill() /
    # insert_text on long text, and the text crosses to the page only once. Only
    # the composer's length comes back (no copy of the text). If the paste does not
    # land, fill() and then insert_text are tried as before.
    # USE_PASTE_INSERT = False (class or one bot) skips the paste; PASTE_MAX_CHARS
    # pastes only prompts up to that many characters (None = any length). A site
    # that takes the paste but leaves the composer short (it may have turned the
    # text into an attachment) gets the paste turned off for the rest of that bot.
    USE_PASTE_INSERT = True
    PASTE_MAX_CHARS: int | None = None
    INSERT_MIN_RATIO = 0.9      # the composer must hold this share of the prompt
    # Seconds a paste may take to show up in the composer. Some editors apply a paste
    # after the event (Quill, Gemini's prompt box, does it on a timer), so the length
    # is polled this long before the paste is judged short.
    PASTE_SETTLE_SEC = 3.0

    # (composer, text) -> {len, handled}: replaces the composer's content with text.
    # textarea / input: the native value setter (so React sees the change) + one
    # input event. contenteditable: selects everything in it, dispatches a paste
    # event carrying text/plain; if no editor handled it, execCommand('insertText').
    # len = characters in the composer afterwards, whitespace not counted (editors
    # turn line breaks into paragraphs); handled = an editor took the paste event.
    PASTE_JS = r"""
        (e, text) => {
            const count = () => ((e.value !== undefined ? e.value : e.innerText) || '')
                .replace(/\s+/g, '').length;
            e.focus();
            if (typeof e.value === 'string') {
                const proto = e instanceof HTMLTextAreaElement
                    ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
                Object.getOwnPropertyDescriptor(proto, 'value').set.call(e, text);
                e.dispatchEvent(new Event('input', {bubbles: true}));
                return {len: count(), handled: true};
            }
            const sel = window.getSelection();
            const range = document.createRange();
            range.selectNodeContents(e);
            sel.removeAllRanges();
            sel.addRange(range);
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
        Output: str - the text in it, stripped ("" if it cannot be read).
        """
        try:
            return (await composer.evaluate(
                "e => (e.value !== undefined ? e.value : e.innerText) || ''")).strip()
        except Exception:
            return ""

    async def _composer_len(self, composer) -> int:
        """
        Inputs: composer (Locator) - the message composer.
        Output: int - characters in it, whitespace not counted (0 if it cannot be
        read). Only the number is sent back from the page, not the text.
        """
        try:
            return int(await composer.evaluate(self.COMPOSER_LEN_JS))
        except Exception:
            return 0

    async def _paste_prompt(self, composer, prompt_text: str) -> bool:
        """
        Inputs: composer (Locator) - the message composer; prompt_text (str).
        Output: bool - True when one paste (PASTE_JS) left at least INSERT_MIN_RATIO
        of the prompt's characters in the composer (whitespace ignored; an editor
        that took the paste event gets PASTE_SETTLE_SEC to insert it). False when
        the paste is off (USE_PASTE_INSERT), the prompt is longer than
        PASTE_MAX_CHARS, the page raised an error, or too little landed; the caller
        then uses fill(). When an editor took the paste but the composer stayed
        short, USE_PASTE_INSERT is set False on this bot. Never raises.
        """
        if not self.USE_PASTE_INSERT:
            return False
        if self.PASTE_MAX_CHARS and len(prompt_text) > self.PASTE_MAX_CHARS:
            return False
        tag = self.__class__.__name__.removesuffix("Session")
        try:
            res = await composer.evaluate(self.PASTE_JS, prompt_text)
        except Exception as exc:
            print(f"[{tag}] Paste failed ({type(exc).__name__}: {exc}); using fill().")
            return False

        want = self._nonspace_len(prompt_text)
        got = int((res or {}).get("len") or 0)
        if got < self.INSERT_MIN_RATIO * want and (res or {}).get("handled"):
            # The editor took the paste event: it may insert the text a moment later.
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self.PASTE_SETTLE_SEC
            while got < self.INSERT_MIN_RATIO * want and loop.time() < deadline:
                await asyncio.sleep(0.1)
                got = max(got, await self._composer_len(composer))
        if got >= self.INSERT_MIN_RATIO * want:
            return True
        if (res or {}).get("handled"):
            self.USE_PASTE_INSERT = False
            print(f"[{tag}] The page took the paste but the composer holds only "
                  f"{got}/{want} chars (the site may have made it an attachment). "
                  "Paste is off for this session; using fill(). Set PASTE_MAX_CHARS "
                  f"on {self.__class__.__name__} to paste only shorter prompts.")
        else:
            print(f"[{tag}] Paste left {got}/{want} chars in the composer; using fill().")
        return False

    def _log_insert(self, method: str, prompt_text: str, started: float,
                    note: str = "") -> None:
        """
        Inputs: method (str) - how the prompt went in ("paste", "fill()",
        "insert_text"); prompt_text (str); started (float) - loop time when the
        insertion began; note (str) - extra text for the log line.
        Output: None. Prints one line per prompt, e.g. "[Gemini] Prompt inserted with
        paste (14,812 chars, 0.21s).", and keeps the method in self.last_insert_method.
        """
        tag = self.__class__.__name__.removesuffix("Session")
        took = asyncio.get_running_loop().time() - started
        self.last_insert_method = method
        print(f"[{tag}] Prompt inserted with {method} "
              f"({len(prompt_text):,} chars, {took:.2f}s){note}.")

    async def _insert_prompt(self, composer, prompt_text: str):
        """
        Inputs: composer (Locator) - the message composer; prompt_text (str).
        Output: Locator - the composer that now holds the prompt (it replaces whatever
        was in it). Brings the tab to the front, then tries one synthetic paste
        (_paste_prompt). If that does not land, fill() with FILL_TIMEOUT_MS. If fill()
        stalls (a throttled or frozen tab), finds the composer again, focuses it,
        clears what is in it and types the prompt with keyboard.insert_text (CDP
        Input.insertText: no visibility / frame checks). Raises RuntimeError if the
        composer then holds less than INSERT_MIN_RATIO of the prompt (spaces ignored).
        Whichever method worked is logged with its time (_log_insert).
        """
        tag = self.__class__.__name__.removesuffix("Session")
        started = asyncio.get_running_loop().time()
        try:
            await self.page.bring_to_front()
        except Exception:
            pass

        if await self._paste_prompt(composer, prompt_text):
            self._log_insert("paste", prompt_text, started)
            return composer

        try:
            await composer.fill(prompt_text, timeout=self.FILL_TIMEOUT_MS)
            self._log_insert("fill()", prompt_text, started)
            return composer
        except Exception as exc:
            print(f"[{tag}] fill() stalled ({type(exc).__name__}); "
                  "typing the prompt with insert_text instead.")

        composer = await self.get_composer()
        await composer.evaluate("e => e.focus()")
        if await self._composer_len(composer):         # clear only what is there
            await self.page.keyboard.press("Control+A")
            await self.page.keyboard.press("Delete")
        await self.page.keyboard.insert_text(prompt_text)

        got = await self._composer_len(composer)
        want = self._nonspace_len(prompt_text)
        if not got or got < self.INSERT_MIN_RATIO * want:
            raise RuntimeError(
                f"Prompt was not inserted into the {tag} composer ({got}/{want} "
                f"chars). Current URL: {self.page.url}")
        self._log_insert("insert_text", prompt_text, started, note=", after fill() stalled")
        return composer

    # ------------------------------------------------------------------
    # Provider hooks
    # ------------------------------------------------------------------

    @abstractmethod
    async def _resume_chat(self, chat_title: str) -> bool:
        """Inputs: chat_title (str). Output: bool - True if an existing chat was resumed."""
        raise NotImplementedError

    @abstractmethod
    async def _save_chat_token(self, chat_title: str) -> bool:
        """Inputs: chat_title (str). Output: bool - True if the conversation ID was saved."""
        raise NotImplementedError

    @abstractmethod
    async def _initialize_provider(self):
        """Inputs: none. Output: None. Provider-specific browser initialization."""
        raise NotImplementedError

    @abstractmethod
    async def is_logged_in(self) -> bool:
        """Inputs: none. Output: bool - whether the provider is logged in."""
        raise NotImplementedError

    @abstractmethod
    async def ensure_chat(self, chat_title: str) -> bool:
        """Inputs: chat_title (str). Output: bool - resumed/created the chat."""
        raise NotImplementedError

    @abstractmethod
    async def get_composer(self):
        """Inputs: none. Output: the provider's message composer locator."""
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
        """ """
        raise NotImplementedError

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
            await self.page.goto(url, wait_until="domcontentloaded")
            await self.page.wait_for_timeout(self.CHECK_REDIRECT_TIMEOUT_MS)
            wanted = urlparse(url).path.rstrip("/")
            actual = urlparse(self.page.url).path.rstrip("/")
            if wanted != actual:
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
        log/<time>/meta.json as "chat_delete" and prints one summary line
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

    async def delete_current_chat(self) -> bool:
        """
        Inputs: none.
        Output: bool - True if the chat was deleted, False if the deletion failed.
        Deletes the open chat with the provider's delete_current_chat_from_recents.
        With VERIFY_DELETE (default) the chat's old URL is then opened again
        (verify_chat_deleted): when it still shows the chat's messages the delete
        counts as failed. The result is printed ("[Pipeline] Chat delete result:")
        and written into log/<time>/meta.json as "chat_delete" (url, deleted,
        verified: true / false / null = not checked, error, at). After a successful
        deletion the chat's local record folder log/<chat title>/ is removed too
        (_delete_chat_record), so the next run starts a new chat at once; after a
        failed one it is kept, so the chat can still be resumed. Never raises, so
        it is safe in a `finally` block and won't hide the original exception.
        """
        url = None
        try:
            if self.page is not None and not self.page.is_closed():
                url = self.page.url
        except Exception:
            pass
        status = {"url": url, "deleted": False, "verified": None, "error": None,
                  "at": datetime.now().isoformat(timespec="seconds")}

        try:
            print("[Pipeline] Deleting the conversation from Recents...")
            await self.delete_current_chat_from_recents()
            print("[Pipeline] Conversation deleted from Recents.")
        except Exception as e:
            print(f"[Pipeline] Could not delete the conversation from Recents: {e}")
            status["error"] = str(e) or e.__class__.__name__
            self._record_delete(status)
            return False

        status["deleted"] = True
        if self.VERIFY_DELETE and url and urlparse(url).path.strip("/"):
            status["verified"] = await self.verify_chat_deleted(url)
        if status["verified"] is False:
            status["deleted"] = False
            status["error"] = ("the delete reported success, but the old chat URL "
                               "still opens with its messages")
            self._record_delete(status)
            return False

        self._record_delete(status)
        self._delete_chat_record()
        return True

    def _delete_chat_record(self) -> None:
        """
        Inputs: none.
        Output: None. Removes the folder log/<chat title>/ (the resume token
        meta.json and anything else in it). Skipped when there is no chat title,
        when the folder is not a direct subfolder of log/, or when it is (or holds)
        this run's own log folder log/<time>/. Errors are printed, never raised.
        The per-run logs log/<time>/ are kept.
        """
        path = self._token_path()
        if path is None:
            return
        folder = path.parent
        try:
            log_dir = Path("log").resolve()
            target = folder.resolve()
            own = Path(self.session_dir).resolve()
            if target.parent != log_dir or own == target or target in own.parents:
                print(f"[Pipeline] Not removing {folder}: not a chat record folder.")
                return
            if target.is_dir():
                shutil.rmtree(target)
                print(f"[Pipeline] Removed the chat's local record {folder}/.")
        except Exception as e:
            print(f"[Pipeline] Could not remove {folder}/: {e}")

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
        url = getattr(self, "NEW_CHAT_URL", None) or getattr(self, "BASE_URL", None)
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
            await self.page.goto(url, wait_until="domcontentloaded")
            await self.page.wait_for_timeout(self.CHECK_REDIRECT_TIMEOUT_MS)

            wanted = urlparse(url).path.rstrip("/")
            actual = urlparse(self.page.url).path.rstrip("/")
            if wanted != actual:           # redirected away: chat is gone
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
                print("[Session] Falling back to a new chat.")

        if not resumed and self.chat_title:
            resumed = await self._resume_chat(self.chat_title)
            if resumed:
                resumed = await self._really_resumed("saved chat")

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
        Output: None. After a chat is resumed, takes over the file history of the
        newest earlier session of the same chat (log/*/meta.json with the same URL
        path), so the files sent there count as sent here and their versions can be
        restored. Never raises.
        """
        try:
            here = urlparse(self.page.url).path.rstrip("/")
        except Exception:
            return
        if not here:
            return
        best: tuple[str, Path] | None = None
        for meta_path in self.log_root.glob("*/meta.json"):
            if meta_path.parent.resolve() == self.session_dir.resolve():
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if (not isinstance(meta, dict)
                    or urlparse(meta.get("url") or "").path.rstrip("/") != here):
                continue
            started = str(meta.get("chat_start_time") or meta_path.parent.name)
            if best is None or started > best[0]:
                best = (started, meta_path.parent)
        if best is not None:
            try:
                if self.file_history.adopt(best[1]):
                    print(f"[Session] File history taken over from {best[1]}")
            except Exception as e:
                print(f"[Session] Could not take over the file history: {e}")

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
        reply = await self.send_prompt(skill.rstrip() + "\n\n" + SKILL_SETUP_NOTE)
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
    INLINE_MAX_CHARS = 18_000

    # Split a single text file longer than SPLIT_FILE_MAX_CHARS into parts, cut
    # only at line ends (never inside a line), one message per part, instead of
    # attaching it. Set either on the class or on one bot (bot.SPLIT_LARGE_FILES
    # = False) to change it. A file too big for one message is attached when this
    # is off. Each part holds at most min(SPLIT_FILE_MAX_CHARS, message budget) -
    # PART_HEAD_ROOM characters, except a single line longer than that, which
    # goes alone in its own part, uncut.
    SPLIT_LARGE_FILES = True
    SPLIT_FILE_MAX_CHARS = 15_000

    PARTIAL_FILES_NOTE = (
        "This is some of the files needed (one message holds at most {limit} "
        "characters). If it is not enough, ask for the other files still needed, "
        "one per line: ### extra file needed: <path>: [all]\n"
        "Not sent yet: {names}"
    )

    # Sent with every part but the last of a text file too big for one message
    # (or longer than SPLIT_FILE_MAX_CHARS): the parts go out back to back, their
    # replies ignored.
    PART_NOTE = "(Part {i} of {n} of `{name}`: the file continues in the next message.)"
    PART_LAST_NOTE = "(Part {n} of {n} of `{name}`: the file is complete.)"
    PART_WAIT_NOTE = "More follows in the next message - do not answer yet, reply only with OK."
    PART_HEAD_ROOM = 400      # chars kept free in a part message for its header and note
    # Sent with every file message but the last when the files asked for need
    # more than one message (each message holds at most INLINE_MAX_CHARS).
    MORE_FILES_NOTE = ("More of the files you asked for follow in the next message - "
                       "do not answer yet, reply only with OK.")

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
        SPLIT_FILE_MAX_CHARS, so it goes in line-cut parts instead of whole.
        """
        return bool(self.SPLIT_LARGE_FILES) and len(text) > self.SPLIT_FILE_MAX_CHARS

    def _split_part_size(self, budget: int) -> int:
        """
        Inputs: budget (int) - characters one file message may hold.
        Output: int - most content characters per part: the smaller of
        SPLIT_FILE_MAX_CHARS and budget, minus PART_HEAD_ROOM (at least 1000).
        """
        return max(min(self.SPLIT_FILE_MAX_CHARS, budget) - self.PART_HEAD_ROOM, 1000)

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
            heads.append(f"### Content of `{name}` (part {i}/{n}, lines {start}-{end}):")
            if len(chunk) > size:
                print(f"[Upload] {name}: part {i} is one line of {len(chunk)} chars "
                      f"(over {size}); sent whole, not cut.")
            start = end + 1
        for i, chunk in enumerate(parts[:-1], 1):
            await self.send_prompt(
                f"{heads[i - 1]}\n{chunk}\n\n"
                + self.PART_NOTE.format(i=i, n=n, name=name) + "\n" + self.PART_WAIT_NOTE)
        return (f"\n{heads[-1]}\n{parts[-1]}\n"
                + self.PART_LAST_NOTE.format(n=n, name=name))

    # Files with a hierarchy (code, LaTeX, Markdown; see local/file_outline.py)
    # asked for without brackets get their hierarchy first when they are at least
    # this long; shorter ones are sent whole. "[hierarchy]" always gets it,
    # "[all]" always gets the whole file.
    # Files with a hierarchy (code, LaTeX, Markdown; see local/file_outline.py) are
    # asked for in two steps. HIERARCHY_FIRST on (default): the FIRST request for
    # such a file always gets only its hierarchy, however short the file is, and
    # brackets ([all] too) in that first request are ignored (FIRST_REQUEST_NOTE);
    # every later request with brackets gets the parts named, or [all] the whole
    # file; a later request without brackets gets the hierarchy again. Files
    # without a hierarchy (.txt, .json, config files, ...) always come whole.
    # Which files already had their hierarchy sent is kept in the file history
    # (FileHistory.hierarchy_shown), so a resumed chat remembers it.
    # HIERARCHY_FIRST off: the old rule - a file asked for without brackets gets
    # its hierarchy only when it is at least HIERARCHY_MIN_CHARS long, shorter
    # ones come whole, and brackets work on the first request too.
    HIERARCHY_FIRST = True
    HIERARCHY_MIN_CHARS = 6000
    HIERARCHY_NOTE = (
        "Ask only for the parts you need: ### extra file needed: {name}: "
        "[kind, name][kind, name] (titles as above, outermost first; a comma = "
        "another part), or {name}: [all] if you really need the whole file."
    )
    FIRST_REQUEST_NOTE = (
        "`{name}` was asked for with brackets, but this is your first request for it: "
        "the first request for a file must name the file only (no brackets) and always "
        "gets its hierarchy, so the brackets were ignored. Now ask for the parts you "
        "need, with brackets."
    )
    PARTS_MISSING_NOTE = "Not found in `{name}`: {parts} - use the titles of its hierarchy below."

    def _hierarchy_shown(self, path: Path) -> bool:
        """
        Inputs: path (Path) - a requested file.
        Output: bool - its hierarchy was already sent in this chat (file history);
        False when the session has no file history.
        """
        history = getattr(self, "file_history", None)
        return bool(history is not None and history.hierarchy_shown(path))

    def _mark_hierarchy(self, path: Path) -> None:
        """
        Inputs: path (Path) - a file whose hierarchy goes into the next message.
        Output: None. Records it in the file history (FileHistory.mark_hierarchy);
        errors are printed, never raised.
        """
        history = getattr(self, "file_history", None)
        if history is None:
            return
        try:
            history.mark_hierarchy(path)
        except Exception as e:
            print(f"[History] Could not record the hierarchy of {path.name}: {e}")

    def _answer_block(self, name: str, path: Path, text: str,
                      paths: list[list[str]]) -> tuple[str, bool]:
        """
        Inputs: name (str) - the file as asked; path (Path) - where it is; text
        (str) - its content; paths (list[list[str]]) - what was asked for it
        (parse_extra_file_request: [] = no brackets, [["all"]], [["hierarchy"]],
        or title paths such as [["[h2, Install]", "[h3, Linux]"]]).
        Output: (block, whole) - the text to paste for this file and whether it is
        the whole file. An empty file and a file without a hierarchy
        (file_outline.build is None: .txt, .json, config files, ...) give the whole
        file ("### Content of"), whatever was asked. A file with a hierarchy:
          * first request (HIERARCHY_FIRST, its hierarchy not sent yet in this
            chat): only the hierarchy ("### Hierarchy of", with line ranges and
            sizes) and HIERARCHY_NOTE, also when the request had brackets or [all]
            (then FIRST_REQUEST_NOTE says they were ignored);
          * later: [all] gives the whole file; title paths give only those parts
            ("### Part of", lines kept as in the file), a path that is not found
            is named with PARTS_MISSING_NOTE and the hierarchy is added; no
            brackets or [hierarchy] give the hierarchy again.
        With HIERARCHY_FIRST off, a file asked for without brackets that is
        shorter than HIERARCHY_MIN_CHARS comes whole, and brackets work at once.
        Every answer that holds the hierarchy is recorded (_mark_hierarchy).
        """
        whole = f"\n### Content of `{name}`:\n{text}"
        if not text.strip():
            return (f"\n### Content of `{name}`:\n"
                    "[THIS FILE EXISTS BUT IS EMPTY (0 characters of content). "
                    "There is nothing to patch: write its full content with "
                    f"'### This is a modified code:{name}' (no %%% part).]"), True
        explicit = [file_outline.HIERARCHY] in paths
        parts = [p for p in paths if p not in (["all"], [file_outline.HIERARCHY])]
        first = self.HIERARCHY_FIRST and not self._hierarchy_shown(path)
        if not first and (["all"] in paths or (
                not self.HIERARCHY_FIRST and not paths
                and len(text) < self.HIERARCHY_MIN_CHARS)):
            return whole, True
        root = file_outline.build(path, text, getattr(self, "script_helper", None))
        if root is None:
            return whole, True

        n_lines = len(text.splitlines())
        hierarchy = (f"\n### Hierarchy of `{name}` ({len(text):,} chars, {n_lines} lines; "
                     "its content is not sent yet):\n" + file_outline.render(root, text)
                     + "\n" + self.HIERARCHY_NOTE.format(name=name))
        if first:
            self._mark_hierarchy(path)
            ignored = [p for p in paths if p != [file_outline.HIERARCHY]]
            print(f"[Upload] {name}: hierarchy (first request"
                  + (", brackets ignored)" if ignored else ")"))
            note = ("\n" + self.FIRST_REQUEST_NOTE.format(name=name)) if ignored else ""
            return hierarchy + note, False

        blocks, not_found = [], []
        for titles in parts:
            node = file_outline.find(root, titles)
            if node is None:
                not_found.append("".join(titles))
                continue
            blocks.append(f"\n### Part of `{name}`: {''.join(titles)} "
                          f"(lines {node['start']}-{node['end']}):\n"
                          + file_outline.extract(text, node))
        if not_found:
            blocks.append("\n" + self.PARTS_MISSING_NOTE.format(
                name=name, parts=", ".join(not_found)))
        if not blocks or not_found or explicit:
            blocks.append(hierarchy)
            self._mark_hierarchy(path)
        print(f"[Upload] {name}: "
              + (f"{len(parts) - len(not_found)} part(s)" if parts else "hierarchy")
              + (f", not found: {not_found}" if not_found else ""))
        return "".join(blocks), False

    def _wants_table_schema(self, path: str | Path, asked: list[list[str]]) -> bool:
        """
        Inputs: path (str|Path) - a .csv/.tsv/.xlsx/... file; asked - what was asked
        for it (parse_extra_file_request).
        Output: bool - True when its structure should be sent instead of its data:
        not [all], and either [hierarchy] / a title path was asked, the file is a
        workbook (binary), or it is a text table of at least HIERARCHY_MIN_CHARS.
        """
        if ["all"] in asked:
            return False
        if asked or Path(path).suffix.lower() not in table_helper.TEXT_TABLE_EXTS:
            return True
        try:
            return Path(path).stat().st_size >= self.HIERARCHY_MIN_CHARS
        except OSError:
            return False

    MISSING_FILES_NOTE = (
        "These files do not exist in the project: {names}. Do not ask for them "
        "again. Only the files listed in the structure tree exist; create every "
        "file that is missing now with '### This is a newfile code' windows and "
        "give the changes in the required format."
    )

    ALREADY_SENT_NOTE = (
        "Already sent earlier in this chat and not changed since: {names}. Do not ask "
        "for them again: find them in the chat history (look for '### Content of "
        "`<path>`'). Only if you really cannot find one, ask once more and it is sent "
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
        Output: str - the LLM's reply (to the last message). Finds the files
        locally and pastes, per file, what was asked (_answer_block: the whole
        file, the named parts, or the hierarchy first), in the order asked, as
        many per message as fit
        INLINE_MAX_CHARS: when they need more than one message, the earlier
        messages are sent right away with MORE_FILES_NOTE (their replies are
        ignored) and the last one carries the notes and gets the real reply, so
        every text file that fits a message is sent without the LLM asking again.
        With SPLIT_LARGE_FILES on, a whole text file longer than
        SPLIT_FILE_MAX_CHARS (or too big for one message) is pasted in parts cut
        at line ends (_send_file_parts: one message per part, back to back, the
        last part in this message) instead of being attached.
        Otherwise a text file that alone exceeds the limit and non-text files are
        attached (verified). If the attachment does not appear, a text file too
        big for any message is pasted in parts; other files are pasted
        only if they still fit, else listed as not sent (PARTIAL_FILES_NOTE, so
        the LLM can ask again).
        Files that do not exist are named in MISSING_FILES_NOTE, which tells
        the LLM to create them instead of asking again; when none of the
        requested files exists, that note is the whole answer. Files of the
        Ignore list are never sent (search_local_files gives them their own
        reason).
        Every request is recorded in self.file_history (meta.json "files_given"):
        a file asked for whose current version was already sent in this chat is
        not sent again - ALREADY_SENT_NOTE tells the LLM to look for it in the
        chat history (asked once more after that, it is sent again); a file
        changed since it was sent is a new version and is sent. Every file pasted
        (whole or in parts) or attached here is marked "sent" (a hierarchy or
        requested parts are not, so [all] can still be asked for). An answer that
        holds a hierarchy or parts counts as partial (self._last_upload_partial),
        so the LLM's follow-up request is counted as a follow-up in
        resolve_file_requests.
        """
        found, missing = self.search_local_files(request, search_root)

        for name, path in found.items():
            print(f"[Upload] {name} -> {path}")
        for name, reason in missing.items():
            print(f"[Upload] {name}: {reason}")

        history = self.file_history
        already: list[str] = []
        for name, path in list(found.items()):
            if history.ask(path) == "already sent":
                already.append(name)
                del found[name]
                print(f"[Upload] {name}: already sent earlier in this chat (unchanged)")

        not_there = [n for n, reason in missing.items() if reason == "file not found"]
        lines = [note] if note else []
        if missing:
            lines.append("Could not provide:")
            lines += [f"- {name}: {reason}" for name, reason in missing.items()]
        if not_there:
            lines.append(self.MISSING_FILES_NOTE.format(names=", ".join(not_there)))
        if already:
            lines.append(self.ALREADY_SENT_NOTE.format(
                names=", ".join(f"`{n}`" for n in already)))
        self._last_upload_partial = False
        if not found:
            return await self.send_prompt("\n".join(lines))

        limit = self.INLINE_MAX_CHARS
        # Keep room for the "not sent yet" note in case it is needed.
        budget = limit - len(self.PARTIAL_FILES_NOTE) - sum(len(n) + 2 for n in found)
        used = len("\n".join(lines))

        def fits(block: str) -> bool:
            """Inputs: block (str) - text to add. Output: bool - it fits the budget."""
            return used + 1 + len(block) <= budget

        def content_block(name: str, text: str) -> str:
            """Inputs: name (str), text (str). Output: str - the pasted block for one file."""
            if not text.strip():
                return (
                    f"\n### Content of `{name}`:\n"
                    "[THIS FILE EXISTS BUT IS EMPTY (0 characters of content). "
                    "There is nothing to patch: write its full content with "
                    "'### This is a modified code:{name}' (no %%% part).]"
                    .replace("{name}", name)
                )
            return f"\n### Content of `{name}`:\n{text}"

        to_attach: dict[str, Path] = {}
        texts: dict[str, str] = {}             # text files among to_attach (can be split)
        split_only: dict[str, str] = {}        # parts / hierarchy too big for one message
        split_whole: dict[str, tuple[Path, str]] = {}   # whole files sent in line-cut parts
        outlined = False                       # some file got a hierarchy or parts
        deferred: list[str] = []
        sent: list[Path] = []                  # pasted or attached (any message)
        # Text files that fit a message are packed, in the asked order, into
        # groups of at most one message each; every group but the last is sent
        # right away (MORE_FILES_NOTE), the last one goes with this message.
        room = budget - used
        groups: list[list[str]] = [[]]
        for name, path in found.items():
            asked = request.get(name, [])
            block = None
            if table_helper.is_table(path) and self._wants_table_schema(path, asked):
                block = await asyncio.to_thread(self._table_schema_block, name,
                                                Path(path), search_root)
            if block is not None:              # a table: its structure, not its data
                outlined = True
                group_len = sum(1 + len(b) for b in groups[-1])
                if groups[-1] and group_len + 1 + len(block) > room:
                    groups.append([])
                groups[-1].append(block)
                continue
            try:
                text = Path(path).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                to_attach[name] = Path(path)
                continue

            block, whole = self._answer_block(name, Path(path), text, asked)
            outlined = outlined or not whole
            if whole and (self._should_split(text)
                          or (self.SPLIT_LARGE_FILES and len(block) > budget)):
                split_whole[name] = (Path(path), text)   # over the threshold: in parts
                continue
            if len(block) > budget:            # too big for any message
                if whole:                      # attach it (else: in parts)
                    to_attach[name] = Path(path)
                    texts[name] = text
                else:
                    split_only[name] = block.lstrip("\n")
                continue
            group_len = sum(1 + len(b) for b in groups[-1])
            if groups[-1] and group_len + 1 + len(block) > room:
                groups.append([])              # this file starts the next message
            groups[-1].append(block)
            if whole:
                sent.append(Path(path))

        for i, group in enumerate(groups[:-1], 1):
            print(f"[Upload] Files message {i}/{len(groups)} sent ahead "
                  f"({len(group)} file(s)); the rest follow.")
            await self.send_prompt("\n".join(group).lstrip("\n") + "\n\n"
                                   + self.MORE_FILES_NOTE)
        for block in groups[-1]:
            lines.append(block)
            used += 1 + len(block)

        for name, (path, text) in split_whole.items():   # large whole files: in parts
            last = await self._send_file_parts(name, text, self._split_part_size(budget))
            if not fits(last):                 # last part as its own message too
                await self.send_prompt(last.lstrip("\n") + "\n\n" + self.PART_WAIT_NOTE)
                last = f"\n(`{name}` was sent in parts in the messages above.)"
            lines.append(last)
            used += 1 + len(last)
            sent.append(path)

        for name, block in split_only.items():    # big parts / hierarchy: in parts
            last = await self._send_file_parts(f"{name} (requested parts)", block,
                                               budget - self.PART_HEAD_ROOM)
            if not fits(last):
                await self.send_prompt(last.lstrip("\n") + "\n\n" + self.PART_WAIT_NOTE)
                last = f"\n(The requested parts of `{name}` were sent in the messages above.)"
            lines.append(last)
            used += 1 + len(last)

        if to_attach:
            try:
                await self._attach_files(list(to_attach.values()))
                if await self._attachments_visible(list(to_attach.values())):
                    lines.append("Attached files: " + ", ".join(to_attach))
                    sent += list(to_attach.values())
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
                        await self.send_prompt(block.lstrip("\n") + "\n\n"
                                               + self.PART_WAIT_NOTE)
                        block = f"\n(`{name}` was sent in parts in the messages above.)"
                    lines.append(block)
                    used += 1 + len(block)
                    sent.append(Path(path))
                    continue
                block = content_block(
                    name, Path(path).read_text(encoding="utf-8", errors="replace"))
                if fits(block):
                    lines.append(block)
                    used += 1 + len(block)
                    sent.append(Path(path))
                else:
                    deferred.append(name)

        self._last_upload_partial = bool(deferred) or outlined
        if deferred:
            print(f"[Upload] Message limit ({limit} chars) reached; not sent yet: {deferred}")
            lines.append("\n" + self.PARTIAL_FILES_NOTE.format(
                limit=limit, names=", ".join(deferred)))

        for path in sent:                      # held-back files stay "asked for"
            history.mark_sent(path)
        return await self.send_prompt("\n".join(lines))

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
    MAX_FILE_REQUEST_ROUNDS = 30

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
                solution = await self.send_prompt(answer)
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
        "done" (any spelling local/task_checklist.normalize_status accepts); False
        without a checklist, for an unreadable one, or when an item is not done.
        """
        _, raw = split_checklist(text)
        if raw is None:
            return False
        items, error = parse_checklist(raw)
        return not error and bool(items) and all(v == DONE for v in items.values())

    MAX_TABLE_QUERIES = 10     # table queries answered in a row before giving up
    TABLE_QUERY_DONE_NOTE = (
        "Send another table query if you need other parts of a table, or give the "
        "changes in the required format."
    )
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
    TABLE_SCHEMA_NOTE = (
        "The data is not sent. To read rows or values, reply with one window: "
        "### This is a table query: {name}, then ONE read-only SQL statement "
        "(DuckDB) on the sources above, e.g. SELECT ... FROM ... WHERE ... LIMIT 50; "
        "I run it and send you the result (at most {rows} rows). Ask {name}: [all] "
        "only if you need the whole file."
    )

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
        return (f"\n### Hierarchy of table `{name}` (its data is not sent yet):\n"
                f"{res.get('text', '').rstrip()}\n"
                + self.TABLE_SCHEMA_NOTE.format(name=name, rows=table_helper.MAX_ROWS))

    # ------------------------------------------------------------------
    # Project file sync
    # ------------------------------------------------------------------
    # Subbots whose site has project file storage set this True and override
    # the four _project_* methods below.
    SUPPORTS_PROJECT_FILES: bool = False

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

    async def pause_if_requested(self, composer=None) -> bool:
        """Inputs: composer. Output: bool. Backward-compatible alias of pause_before_next_send()."""
        return await self.pause_before_next_send(composer)

    # ------------------------------------------------------------------
    # External action overlay
    # ------------------------------------------------------------------

    async def wait_for_external_action(self, problem: str, action: str) -> bool:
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
        Output: None. Waits until generation finished and the composer is usable
        again; raises RuntimeError after 120s.
        """
        self.ensure_running()
        print("[System] Waiting for agent to finish...")

        timeout, interval, elapsed = 120, 0.5, 0
        stop_selectors = getattr(self, "STOP_BUTTON_SELECTORS", [])

        while elapsed < timeout:
            try:
                generating = False
                for selector in stop_selectors:
                    stop_button = self.page.locator(selector).first
                    if await stop_button.count() > 0 and await stop_button.is_visible():
                        generating = True
                        break

                composer = await self.get_composer()
                composer_ready = (
                    await composer.is_visible() and await composer.is_editable()
                )

                if composer_ready and not generating:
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
        Output: None. Cleans up browser resources.
        """
        print("[System] Cleaning up and shutting down LLM browser...")

        self.running = False
        self.initialized = False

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

        self.context = None
        self.page = None
