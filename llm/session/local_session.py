"""
llm/session/local_session.py - a local LLM (Ollama, LM Studio, llama.cpp server, vLLM,
...) reached over its OpenAI-compatible HTTP API (POST <url>/chat/completions).

No browser is opened. The rest of ChatSession (logging, rounds, resume tokens, chat
delete, the agents) works unchanged because this session keeps a tiny stand-in "page"
(_LocalPage) whose .url is the chat's address, local-llm://chat/c/<id>. Each chat is a
JSON file log/local_chats/<id>.json holding the model and the whole message list, so a
chat can be resumed (by URL or by chat title) and deleted like a web chat.

Settings (constructor arguments, else environment variables, else the defaults):
    base_url  LOCAL_LLM_URL      http://localhost:11434/v1   (Ollama; LM Studio: :1234/v1)
    model     LOCAL_LLM_MODEL    the first model the server lists at <url>/models
    api_key   LOCAL_LLM_API_KEY  none (sent as "Authorization: Bearer <key>" when set)
"""
import asyncio
import json
import os
import re
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from llm.session.llm_session import ChatSession


class _LocalPage:
    """
    Stand-in for a Playwright page: only what ChatSession and the runner read without a
    browser (url, is_closed, goto, wait_for_timeout, close, on, evaluate).
    """

    def __init__(self, session: "LocalSession", url: str):
        """
        Inputs: session (LocalSession) - owner (tells which chats exist); url (str).
        Output: None.
        """
        self._session = session
        self.url = url
        self._closed = False

    def is_closed(self) -> bool:
        """Inputs: none. Output: bool - close() was called."""
        return self._closed

    async def goto(self, url: str, **_kw) -> None:
        """
        Inputs: url (str) - a chat address (other keyword arguments ignored).
        Output: None. Stays on url when its chat file exists; otherwise "redirects" to
        the new-chat address, as a site does for a deleted chat.
        """
        chat_id = self._session.chat_id_from_url(url)
        if chat_id and self._session.chat_file(chat_id).is_file():
            self.url = url
        else:
            self.url = self._session.NEW_CHAT_URL

    async def wait_for_timeout(self, ms: float) -> None:
        """Inputs: ms (float). Output: None. Nothing to wait for locally."""
        return None

    async def evaluate(self, *_a, **_kw):
        """Inputs: ignored. Output: None. There is no page script to run."""
        return None

    def on(self, *_a, **_kw) -> None:
        """Inputs: ignored. Output: None. No page events (the runner hooks "crash")."""
        return None

    async def close(self) -> None:
        """Inputs: none. Output: None. Marks the page closed."""
        self._closed = True


class _NoComposer:
    """Stand-in composer: always visible and editable."""

    async def is_visible(self) -> bool:
        """Inputs: none. Output: bool - True."""
        return True

    async def is_editable(self) -> bool:
        """Inputs: none. Output: bool - True."""
        return True

    async def focus(self) -> None:
        """Inputs: none. Output: None."""
        return None


class LocalSession(ChatSession):
    """
    ChatSession for a local LLM over an OpenAI-compatible chat-completions API.
    Every send_prompt posts the chat's whole message list plus the new prompt, stores
    both turns in log/local_chats/<id>.json and returns the reply text (a <think> block
    of a reasoning model is removed).
    """
    BASE_URL = "local-llm://chat"
    HOST = "local-llm"
    NEW_CHAT_URL = "local-llm://chat/new"
    CHAT_ID_RE = re.compile(r"/c/([0-9a-f]{32})$")
    CHAT_URL_PATH = "/c/{id}"

    DEFAULT_API_URL = "http://localhost:11434/v1"
    CHATS_DIR = Path("log") / "local_chats"
    RESPONSE_TIMEOUT_SEC = 1800       # local models can be slow on long prompts
    CONNECT_TIMEOUT_SEC = 10          # the start-up check of <url>/models
    THINK_RE = re.compile(r"^\s*<think>.*?</think>\s*", re.S)

    # Files cannot be attached: upload_local_files pastes them in parts instead.
    SUPPORTS_PROJECT_FILES = False

    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        temperature: float | None = None,
        agent_skill: str | None = None,
        chat_title: str | None = None,
        headless: bool = True,
    ):
        """
        Inputs: base_url (str|None) - the API root, e.g. http://localhost:11434/v1 (None
        = LOCAL_LLM_URL, else DEFAULT_API_URL); model (str|None) - the model name (None
        = LOCAL_LLM_MODEL, else the server's first model); api_key (str|None) - None =
        LOCAL_LLM_API_KEY; temperature (float|None) - None = the server default;
        agent_skill, chat_title (str|None) - as ChatSession; headless (bool) - unused.
        Output: None (configures the instance; nothing is contacted yet).
        """
        super().__init__(headless=headless, agent_skill=agent_skill, chat_title=chat_title)
        self.api_url = (base_url or os.environ.get("LOCAL_LLM_URL")
                        or self.DEFAULT_API_URL).rstrip("/")
        self.model = model or os.environ.get("LOCAL_LLM_MODEL") or None
        self.api_key = api_key or os.environ.get("LOCAL_LLM_API_KEY") or None
        self.temperature = temperature
        self.messages: list[dict] = []        # the open chat's messages

    # ------------------------------------------------------------------
    # Chat files
    # ------------------------------------------------------------------

    def chat_file(self, chat_id: str) -> Path:
        """Inputs: chat_id (str). Output: Path - log/local_chats/<chat_id>.json."""
        return self.CHATS_DIR / f"{chat_id}.json"

    def _open_chat_id(self) -> str | None:
        """Inputs: none. Output: str|None - the id of the chat on the page, None = new."""
        return self.chat_id_from_url(self.page.url) if self.page else None

    def _load_messages(self) -> None:
        """
        Inputs: none.
        Output: None. Reads the open chat's messages from its file ([] for a new chat
        or an unreadable file).
        """
        chat_id = self._open_chat_id()
        self.messages = []
        if not chat_id:
            return
        try:
            data = json.loads(self.chat_file(chat_id).read_text(encoding="utf-8"))
            self.messages = list(data.get("messages") or [])
        except (OSError, json.JSONDecodeError, AttributeError):
            self.messages = []

    def _save_messages(self) -> None:
        """
        Inputs: none.
        Output: None. Writes self.messages to the open chat's file; a new chat gets its
        id (and the page its address) here.
        """
        chat_id = self._open_chat_id()
        if not chat_id:
            chat_id = uuid.uuid4().hex
            self.page.url = self.chat_url_for(chat_id)
        self.CHATS_DIR.mkdir(parents=True, exist_ok=True)
        self._atomic_write_json(self.chat_file(chat_id),
                                {"model": self.model, "api_url": self.api_url,
                                 "title": self.chat_title, "messages": self.messages})

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------

    def _request(self, path: str, body: dict | None, timeout: float) -> dict:
        """
        Inputs: path (str) - e.g. "/models"; body (dict|None) - JSON to POST (None =
        GET); timeout (float) - seconds.
        Output: dict - the JSON answer. Raises RuntimeError with the server's message
        on an HTTP or connection error.
        """
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.api_url + path, data=data, headers=headers,
                                     method="POST" if body is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            raise RuntimeError(f"Local LLM {self.api_url}{path}: HTTP {exc.code} {detail}")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(f"Local LLM not reachable at {self.api_url}{path}: {exc}")

    # ------------------------------------------------------------------
    # Start-up (no browser)
    # ------------------------------------------------------------------

    async def _initialize_provider(self):
        """
        Inputs: none.
        Output: None. Checks the server (GET <url>/models), picks the first model when
        none was given, and opens a new chat. Raises RuntimeError when the server cannot
        be reached or has no model.
        """
        self.page = _LocalPage(self, self.NEW_CHAT_URL)
        answer = await asyncio.to_thread(self._request, "/models", None,
                                         self.CONNECT_TIMEOUT_SEC)
        names = [m.get("id") for m in answer.get("data") or [] if m.get("id")]
        if not self.model:
            if not names:
                raise RuntimeError(f"The local LLM server at {self.api_url} lists no model; "
                                   "set LOCAL_LLM_MODEL.")
            self.model = names[0]
        elif names and self.model not in names:
            print(f"[Local] Model '{self.model}' is not in the server's list {names}; "
                  "trying it anyway.")
        print(f"[Local] Using {self.model} at {self.api_url}.")

    async def _install_pause_hotkeys(self) -> None:
        """Inputs: none. Output: None. No page, so no hotkeys."""
        return None

    async def is_logged_in(self) -> bool:
        """Inputs: none. Output: bool - always True (no sign-in)."""
        return True

    async def get_composer(self):
        """Inputs: none. Output: _NoComposer - there is no message box."""
        self.ensure_running()
        return _NoComposer()

    async def wait_composer_ready(self, composer) -> None:
        """Inputs: composer (ignored). Output: None."""
        return None

    async def _generating(self) -> bool:
        """Inputs: none. Output: bool - False (a reply is complete when it returns)."""
        return False

    async def _wait_for_agent_done(self) -> None:
        """Inputs: none. Output: None. send_prompt only returns when the reply is done."""
        return None

    async def _chat_has_history(self) -> bool:
        """Inputs: none. Output: bool - the open chat's file holds messages."""
        self._load_messages()
        return bool(self.messages)

    async def _open_new_chat(self) -> None:
        """Inputs: none. Output: None. Leaves the open chat for a new, empty one."""
        self.page.url = self.NEW_CHAT_URL
        self.messages = []

    async def _attach_files(self, paths: list[Path]) -> None:
        """
        Inputs: paths (list[Path]).
        Output: never returns: raises RuntimeError (no attachments), so the caller
        pastes the files instead.
        """
        raise RuntimeError("the local LLM session cannot attach files")

    async def _attachments_visible(self, paths: list[Path], timeout_s: int = 20) -> bool:
        """Inputs: ignored. Output: bool - False."""
        return False

    async def pause_before_next_send(self, composer=None) -> bool:
        """
        Inputs: composer (ignored).
        Output: bool - False. There is no page to edit the prompt in: a pending pause
        request is dropped with a log line.
        """
        if self._pending_pause_reason:
            print(f"[Local] Pause ({self._pending_pause_reason}) skipped: no browser page.")
            self._pending_pause_reason = None
        return False

    async def update_overlay(self, status_msg: str, color: str | None = None):
        """Inputs: status_msg (str), color (ignored). Output: None. Printed instead."""
        print(f"[Local] {status_msg}")

    # ------------------------------------------------------------------
    # Prompt / response
    # ------------------------------------------------------------------

    async def send_prompt(self, prompt_text: str) -> str:
        """
        Inputs: prompt_text (str).
        Output: str - the model's reply (a leading <think>...</think> removed). The
        prompt and the reply are added to the chat file only when the call succeeds.
        Raises RuntimeError on a server error or after RESPONSE_TIMEOUT_SEC.
        """
        self.ensure_running()
        if not self.messages and self._open_chat_id():
            self._load_messages()
        messages = self.messages + [{"role": "user", "content": prompt_text}]
        body = {"model": self.model, "messages": messages, "stream": False}
        if self.temperature is not None:
            body["temperature"] = self.temperature
        print(f"[Local] Prompt length: {len(prompt_text)} ({len(messages)} messages).")
        answer = await asyncio.to_thread(self._request, "/chat/completions", body,
                                         self.RESPONSE_TIMEOUT_SEC)
        try:
            text = answer["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise RuntimeError(f"Unexpected local LLM answer: {str(answer)[:500]}")
        text = self.THINK_RE.sub("", text).strip()
        self.messages = messages + [{"role": "assistant", "content": text}]
        self._save_messages()
        return text

    async def get_response(self) -> str:
        """Inputs: none. Output: str - the open chat's last reply ("" when none)."""
        self._load_messages()
        for msg in reversed(self.messages):
            if msg.get("role") == "assistant":
                return msg.get("content") or ""
        return ""

    # ------------------------------------------------------------------
    # Delete / stop
    # ------------------------------------------------------------------

    async def delete_current_chat_from_recents(self) -> None:
        """
        Inputs: none.
        Output: None. Deletes the open chat's file and opens a new chat. Raises
        RuntimeError when the page is not on a chat.
        """
        chat_id = self._current_chat_id()
        try:
            self.chat_file(chat_id).unlink(missing_ok=True)
        except OSError as exc:
            raise RuntimeError(f"Could not delete local chat {chat_id}: {exc}") from exc
        print(f"[Local] Deleted chat {chat_id}.")
        await self._open_new_chat()

    async def stop(self):
        """
        Inputs: none.
        Output: None. Marks the session stopped; removes the log folder when this
        session never wrote to it.
        """
        self.running = False
        self.initialized = False
        if self.page is not None:
            await self.page.close()
        self.page = None
        try:
            Path(self.session_dir).rmdir()
        except OSError:
            pass
