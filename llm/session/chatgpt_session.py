import asyncio
import json
import re
from pathlib import Path
from llm.session.llm_session import ChatSession


class ContextWindowFull(RuntimeError):
    """
    Inputs: message (str).
    Output: exception raised when a send failed and ChatGPT shows the
    "Context window full" banner instead (see ChatGPTSession._wait_sent).
    """


class ChatGPTSession(ChatSession):
    BASE_URL = "https://chatgpt.com"
    HOST = "chatgpt.com"

    # A chat's address: .../c/<id> (project chats: /g/<project>/c/<id>).
    CHAT_ID_RE = re.compile(r"/c/([^/]+)")
    CHAT_URL_PATH = "/c/{id}"

    DEFAULT_DEBUG_PORT = 9222
    PROFILE_DIR_NAME = "playwright-chrome"

    NEW_TURN_TIMEOUT_SEC = 60          # wait for proof that the prompt was sent
    STOP_BUTTON_APPEAR_TIMEOUT_MS = 10000   # after sending: wait for the stop button to show up (as Gemini)
    RESPONSE_TIMEOUT_SEC = 900              # wait for the reply (its Copy button) to appear
    PAGE_PING_TIMEOUT_SEC = 5          # a healthy page draws a frame within milliseconds
    PAGE_HANG_GRACE_SEC = 30           # a frozen page may recover by itself within this

    COMPOSER_SELECTORS = [
        "[contenteditable='true'].ProseMirror[role='textbox']",
        "div#prompt-textarea[contenteditable='true']",
        "[contenteditable='true'][role='textbox'][aria-label='Chat with ChatGPT']",
        "textarea[data-mobile-composer-prompt]",
        "textarea[aria-label='Chat with ChatGPT']",
    ]

    SEND_BUTTON_SELECTORS = [
        "button[data-composer-submit]",
    ]

    # "Think" mode, switched on before every prompt (_ensure_thinking): the composer's
    # "+" button, the "Thinking" row of its menu, and the "Think" pill the composer
    # shows (aria-pressed="true") while the mode is on.
    THINK_PLUS_SELECTOR = ("button[aria-label='Add files and more'], "
                           "button[data-composer-navigation-target='add-context']")
    THINK_MENU_ITEM_SELECTOR = "button[data-list-navigation-item]"
    THINK_MENU_ITEM_TEXT = "Thinking"
    THINK_MENU_SELECTED_TEXT = "Selected"
    THINK_PILL_RE = re.compile(r"^\s*Think\s*$")
    THINK_TRIES = 3                   # the first try and 2 more
    THINK_CHECK_SEC = 5               # wait for the pill after clicking the menu row

    STOP_BUTTON_SELECTORS = [
        "button[data-testid='stop-button']",
        "#composer-submit-button[aria-label*='Stop' i]",
        "button[data-composer-submit][aria-label*='Stop' i]",
        "button[aria-label*='Stop generating' i]",
        "button[aria-label*='Stop streaming' i]",
        "button[aria-label*='Stop answering' i]",
    ]
    # Marks the assistant's part of a turn (the reply, never your prompt).
    # The current layout marks the roles with data-conversation-role (on a small
    # heading inside each turn); older layouts with data-message-author-role.
    ASSISTANT_SELECTOR = ("[data-conversation-role='assistant'], "
                          "[data-message-author-role='assistant']")
    USER_SELECTOR = "[data-conversation-role='user'], [data-message-author-role='user']"
    # The reply's own body inside a turn (the attribute value is the reply message's
    # id); the older layouts' Markdown containers as fallbacks.
    REPLY_BODY_SELECTORS = (
        "[data-response-body]",
        "[data-markdown-text-style='assistant-message']",
        "[data-message-author-role='assistant'] .markdown",
    )
    # The page's own "Scroll to bottom" button (shown while scrolled up).
    SCROLL_BOTTOM_BUTTON = "button[aria-label='Scroll to bottom']"

    # The Copy button under one reply (one per finished reply). Your own prompt's
    # button is labelled "Copy message", so the exact label never matches it. Copy
    # buttons INSIDE a reply's text (code blocks, tables) are excluded, so only the
    # one in the reply's action bar counts.
    REPLY_COPY_LABEL = "Copy"
    REPLY_COPY_EXCLUDE = ("pre", "code", ".markdown", ".prose")
    REPLY_COPY_SELECTOR = (f"button[aria-label='{REPLY_COPY_LABEL}']"
                           f":not(:is({', '.join(REPLY_COPY_EXCLUDE)}) *)")

    # One element per prompt+reply turn. ChatGPT virtualizes the transcript: turns
    # scrolled off screen are removed from the DOM, so the NUMBER of turns or Copy
    # buttons on the page is not the number of replies in the chat. A turn is
    # therefore found by its data-turn-key (new key = new turn), never by position.
    TURN_SELECTOR = "[data-turn-key]"
    TURN_KEY_ATTR = "data-turn-key"

    # Any message turn of an open chat (ChatSession._chat_has_history): a saved chat
    # that shows none of these was deleted or not found.
    HISTORY_SELECTOR = ("[data-turn-key], li[data-message-role], [data-message-author-role], "
                        f"button[aria-label='Copy message'], {REPLY_COPY_SELECTOR}")

    # "Context window full" banner (<aside role=status>) shown when a send fails
    # because the chat is too long, and its "New chat" button (looked up inside the
    # banner, so the sidebar's own "New chat" link is never clicked).
    CONTEXT_FULL_BANNER = "[role='status']:has(h3:text-is('Context window full'))"
    CONTEXT_FULL_NEW_CHAT = "New chat"
    SUMMARY_SETTLE_SEC = 120          # wait for the new chat's summary to finish
    # After clicking "New chat": wait this long before doing anything else, so ChatGPT
    # finishes opening the new chat (it stays in the same tab; its composer is the
    # empty "Ask ChatGPT" box).
    NEW_CHAT_SETTLE_SEC = 10
    # After a resume: how long the opened chat may take to show the "Context window
    # full" banner (it is drawn after the messages load) - see _really_resumed.
    RESUME_FULL_WAIT_SEC = 8
    # A reply is read from the page (_read_reply) once two reads this far apart agree.
    REPLY_READ_SETTLE_SEC = 0.5
    REPLY_READ_TRIES = 8
    # A code block whose page text starts with its own toolbar ("Python", "Run"): the
    # box was read as drawn, not as source, and may also be cut off (get_response).
    TOOLBAR_LEAK_RE = re.compile(r"(?mi)^(`{3,})([\w+#.-]+)\n\2\n(?:run(?: code)?|preview)\n")

    def __init__(
        self,
        headless: bool = False,
        login_to_chatgpt: bool = False,
        profile_dir: str | Path | None = None,
        debug_port: int | None = None,
        agent_skill: str | None = None,
        chat_title: str | None = None,
    ):
        """
        Inputs: headless (bool); login_to_chatgpt (bool) - persistent Chrome profile
        over CDP; profile_dir (str|Path|None); debug_port (int|None, None = 9222);
        agent_skill (str|None); chat_title (str|None).
        Output: None (configures the instance).
        """
        super().__init__(
            headless=headless,
            agent_skill=agent_skill,
            chat_title=chat_title,
            login=login_to_chatgpt,
            profile_dir=profile_dir,
            debug_port=debug_port,
        )
        # Set when a resumed chat turned out to be full and "New chat" was clicked
        # (_really_resumed): the summary ChatGPT put in the new composer, sent before
        # the next prompt, and a flag so the start-up does not resume the full chat again.
        self._new_chat_summary = ""
        self._left_full_chat = False
        # Every turn key ever seen in this chat (_turn_keys adds to it): a turn ChatGPT
        # adds back while you scroll is never taken for a new one.
        self._seen_turn_keys: set[str] = set()

    # Shown only to logged-out visitors (the "Log in" button selector is unverified).
    LOGGED_OUT_SELECTORS = [
        "form[data-logged-out]",
        "button[data-testid='login-button']",
    ]

    # The logged-out page (chatgpt.com's light layout, form action /unauth-mweb/...)
    # differs from the signed-in one: it has no Think mode, no data-turn-key turns and
    # its reply Copy button is labelled "Copy response" - so the signed-in reply search
    # never finds the reply and the run hangs after the first prompt. Its form keeps
    # the whole chat in a hidden input instead (conversationState: JSON with
    # "messages": [{"id", "role", "content"}]), so the reply is read from there
    # (_get_unauth_response), with the reply's own Copy button as the fallback.
    UNAUTH_STATE_SELECTOR = "form[data-logged-out] input[name='conversationState']"
    UNAUTH_REPLY_COPY_SELECTOR = "[data-assistant-message-actions] button[data-copy-message]"
    # "Chat stopped unexpectedly" (with Retry) under the composer: the reply failed.
    UNAUTH_FAILED_SELECTOR = "[data-composer-submission-status]:not([hidden])"

    async def is_logged_in(self) -> bool:
        """
        Inputs: none.
        Output: bool - True when chatgpt.com shows the composer and no logged-out
        marker (LOGGED_OUT_SELECTORS) is visible; False on a login page, while the
        page has no composer yet (still loading), or when a marker is visible.
        """
        self.ensure_running()

        url = self.page.url.lower()
        if "chatgpt.com" not in url or "/auth" in url:
            return False

        for selector in self.LOGGED_OUT_SELECTORS:
            locator = self.page.locator(selector)
            if await locator.count() and await locator.first.is_visible():
                return False

        for selector in self.COMPOSER_SELECTORS:
            if await self.page.locator(selector).count():
                return True

        return False

    # ------------------------------------------------------------------
    # Turns: found by data-turn-key, never by position (see TURN_SELECTOR)
    # ------------------------------------------------------------------
    async def _turn_keys(self) -> set[str]:
        """
        Inputs: none.
        Output: set[str] - the data-turn-key of every turn currently in the DOM
        (empty set if the page cannot be read).
        """
        try:
            keys = await self.page.locator(self.TURN_SELECTOR).evaluate_all(
                f"els => els.map(e => e.getAttribute('{self.TURN_KEY_ATTR}'))")
        except Exception:
            return set()
        found = {k for k in keys if k}
        self._seen_turn_keys |= found
        return found

    def _turn(self, key: str):
        """
        Inputs: key (str) - a data-turn-key value.
        Output: Locator - the turn with that key.
        """
        return self.page.locator(f"[{self.TURN_KEY_ATTR}={json.dumps(key)}]").first

    async def _new_turn_keys(self, before: set[str]) -> set[str]:
        """
        Inputs: before (set[str]) - turn keys recorded before the prompt was sent.
        Output: set[str] - keys in the DOM now that were not there before.
        """
        return await self._turn_keys() - before

    # Scrolls the conversation (the scrollable box holding the turns) to the very
    # bottom, so the newest turns are in the page: ChatGPT keeps only the turns near
    # the view in the page and removes the others (see TURN_SELECTOR).
    SCROLL_BOTTOM_JS = r"""
        (sel) => {
        const turns = document.querySelectorAll(sel);
        const last = turns[turns.length - 1];
        let el = last ? last.parentElement : null;
        while (el && el !== document.body) {
            const s = getComputedStyle(el);
            if (/(auto|scroll)/.test(s.overflowY) && el.scrollHeight > el.clientHeight) {
                el.scrollTop = el.scrollHeight;
                return true;
            }
            el = el.parentElement;
        }
        window.scrollTo(0, document.documentElement.scrollHeight);
        return false;
        }
        """

    async def _scroll_to_bottom(self) -> None:
        """
        Inputs: none.
        Output: None. Scrolls the chat to its newest turn (SCROLL_BOTTOM_JS), so the
        turn of the prompt just sent and its reply are in the page even after you
        scrolled up. Never raises.
        """
        try:
            button = self.page.locator(self.SCROLL_BOTTOM_BUTTON).first
            if await button.count():
                await self.click_unfocused(button, timeout_ms=2000)
        except Exception:
            pass
        try:
            await self.page.evaluate(self.SCROLL_BOTTOM_JS, self.TURN_SELECTOR)
        except Exception:
            pass

    async def _prompt_turn_key(self, before: set[str], wait_sec: float = 10) -> str | None:
        """
        Inputs: before (set[str]) - turn keys recorded before sending; wait_sec (float) -
        most time to wait for it.
        Output: str | None - the data-turn-key of the turn holding the prompt JUST
        sent: the lowest new turn (not in `before`, below every turn of `before`) that
        holds a user message. Read right after the send, with the chat scrolled to the
        bottom, so it is never an older turn. None when it does not show up in time
        (the reply is then found the old way). Never raises.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_sec
        while True:
            await self._scroll_to_bottom()
            try:
                keys = await self.page.locator(self.TURN_SELECTOR).evaluate_all(
                    f"els => els.map(e => e.getAttribute('{self.TURN_KEY_ATTR}'))")
            except Exception:
                keys = []
            last_old = max((i for i, k in enumerate(keys) if k in before), default=-1)
            if last_old >= 0:                     # the old turns are in view: safe to judge
                found = None
                for key in keys[last_old + 1:]:
                    if not key or key in before:
                        continue
                    try:
                        if await self._turn(key).locator(self.USER_SELECTOR).count():
                            found = key
                    except Exception:
                        pass
                if found:
                    return found
            if loop.time() >= deadline:
                print("[ChatGPT] Could not tell which turn holds the prompt just sent; "
                      "finding the reply without it.")
                return None
            await asyncio.sleep(0.5)

    async def _find_new_reply_button(self, before: set[str], prompt_key: str | None = None):
        """
        Inputs: before (set[str]) - turn keys recorded before the prompt was sent;
        prompt_key (str | None) - the turn holding the prompt just sent
        (_prompt_turn_key), None when unknown.
        Output: Locator | None - the reply Copy button of the NEW, finished assistant
        turn, or None. The chat is scrolled to the bottom first (_scroll_to_bottom), so
        scrolling up by hand cannot leave older turns in the page in place of the new
        ones. With prompt_key: the reply is the FIRST turn from the prompt's own turn
        on (the same turn when ChatGPT keeps prompt and reply together) that has an
        assistant message and a Copy button; when the prompt's turn is not in the page
        (it was removed while out of view), None - never an older reply. Without
        prompt_key (the old way): only turns BELOW the lowest-placed turn of `before`
        count, and nothing is chosen while no turn of `before` is in the page (every
        turn would look new then); the last one that qualifies wins. A turn that holds
        your prompt but no assistant message is always skipped.
        """
        await self._scroll_to_bottom()
        try:
            keys = await self.page.locator(self.TURN_SELECTOR).evaluate_all(
                f"els => els.map(e => e.getAttribute('{self.TURN_KEY_ATTR}'))")
        except Exception:
            return None

        async def reply_button(key):
            """Inputs: key (str). Output: Locator | None - that turn's reply Copy button."""
            turn = self._turn(key)
            try:
                if (await turn.locator(self.USER_SELECTOR).count()
                        and not await turn.locator(self.ASSISTANT_SELECTOR).count()):
                    return None               # your prompt only, no reply yet
                btn = turn.locator(self.REPLY_COPY_SELECTOR)
                return btn.first if await btn.count() else None
            except Exception:
                return None

        if prompt_key:
            if prompt_key not in keys:
                return None                   # not in the page now: never guess
            for key in keys[keys.index(prompt_key):]:
                if not key:
                    continue
                btn = await reply_button(key)
                if btn is not None:
                    return btn                # the first reply after the prompt
            return None

        last_old = max((i for i, k in enumerate(keys) if k in before), default=-1)
        if before and last_old < 0:
            return None                       # no old turn in view: everything looks new
        found = None
        for key in keys[last_old + 1:]:       # DOM order: only below the old turns
            if not key or key in before:
                continue
            btn = await reply_button(key)
            if btn is not None:
                found = btn
        return found

    async def _wait_new_reply(self, before: set[str], timeout_ms: int,
                              prompt_key: str | None = None):
        """
        Inputs: before (set[str]) - turn keys recorded before sending;
        timeout_ms (int) - most time to wait; prompt_key (str | None) - the turn of the
        prompt just sent (see _find_new_reply_button).
        Output: Locator - the Copy button of the new reply, once it exists (ChatGPT
        only shows it when the reply is finished). Raises RuntimeError on timeout.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_ms / 1000
        while loop.time() < deadline:
            self.ensure_running()
            btn = await self._find_new_reply_button(before, prompt_key)
            if btn is not None:
                return btn
            await asyncio.sleep(self.REPLY_POLL_SEC)
        raise RuntimeError(
            f"Timed out after {timeout_ms // 1000}s waiting for the new ChatGPT "
            "reply's Copy button.\n" + await self._describe_new_turns(before))

    async def _describe_new_turns(self, before: set[str]) -> str:
        """
        Inputs: before (set[str]) - turn keys recorded before sending.
        Output: str - for the timeout error: how many turns are on the page, how
        many are in `before`, and for each turn not in `before` (DOM order) its key,
        whether it lies below the old turns, its author markers, its Copy buttons
        (all aria-label="Copy" / those REPLY_COPY_SELECTOR keeps), so the filter
        that rejected the reply shows in the log. Never raises.
        """
        try:
            keys = await self.page.locator(self.TURN_SELECTOR).evaluate_all(
                f"els => els.map(e => e.getAttribute('{self.TURN_KEY_ATTR}'))")
        except Exception as e:
            return f"(could not read the turns: {e})"
        last_old = max((i for i, k in enumerate(keys) if k in before), default=-1)
        lines = [f"Turns on the page: {len(keys)}; recorded before sending: {len(before)}."]
        for i, key in enumerate(keys):
            if not key or key in before:
                continue
            turn = self._turn(key)
            try:
                lines.append(
                    f"  new turn {key!r}: below old turns={i > last_old}, "
                    f"user={await turn.locator(self.USER_SELECTOR).count()}, "
                    f"assistant={await turn.locator(self.ASSISTANT_SELECTOR).count()}, "
                    f"copy buttons={await turn.locator('button[aria-label=Copy]').count()}, "
                    f"kept by REPLY_COPY_SELECTOR="
                    f"{await turn.locator(self.REPLY_COPY_SELECTOR).count()}")
            except Exception as e:
                lines.append(f"  new turn {key!r}: could not inspect ({e})")
        if len(lines) == 1:
            lines.append("  No new turn: the prompt's turn never got a new data-turn-key.")
        return "\n".join(lines)

    async def _wait_sent(self, composer, before: set[str]) -> None:
        """
        Inputs: composer (Locator); before (set[str]) - turn keys recorded before
        sending.
        Output: None once the prompt was clearly sent (wait_prompt_sent): the
        composer is empty (checked first), else a stop button shows or a new turn
        exists. While the send has NOT succeeded, raises ContextWindowFull as soon as
        the "Context window full" banner shows (the send failed because the chat is
        full). Raises RuntimeError after NEW_TURN_TIMEOUT_SEC (the prompt is still in
        the composer).
        """
        async def new_turn() -> bool:
            """Inputs: none. Output: bool - a turn key appeared that was not in `before`."""
            return bool(await self._new_turn_keys(before))

        async def blocked() -> None:
            """Inputs: none. Output: None; raises ContextWindowFull when the banner shows."""
            # Not sent (yet): is it because the context window is full?
            if await self._context_full_visible():
                raise ContextWindowFull(
                    "ChatGPT: send failed, 'Context window full' banner shown.")

        # Shared send (ChatSession.submit_prompt): clicks Send (or Enter), SEND_ATTEMPTS
        # tries, each checked; ContextWindowFull from `blocked` passes through.
        how = await self.submit_prompt(
            composer,
            also=[("stop button", self._generating), ("new turn", new_turn)],
            blocked=blocked)
        print(f"[ChatGPT] Prompt sent ({how}).")

    async def _click_send_button(self, button) -> str | None:
        """
        Inputs: button (Locator) - a ready Send button.
        Output: str | None - "click" when clicked without focus (click_unfocused,
        works in a background tab), else None (submit_prompt then presses Enter).
        """
        try:
            return "click" if await self.click_unfocused(button) else None
        except Exception:
            return None

    # ------------------------------------------------------------------
    # "Context window full": only checked after a send failed (_wait_sent)
    # ------------------------------------------------------------------
    async def _context_full_visible(self) -> bool:
        """
        Inputs: none.
        Output: bool - True if the "Context window full" banner is visible.
        Never raises.
        """
        try:
            return await self.page.locator(self.CONTEXT_FULL_BANNER).first.is_visible()
        except Exception:
            return False

    async def _start_new_chat_from_banner(self) -> str:
        """
        Inputs: none.
        Output: str - text the new chat placed in the composer (its automatic
        summary, "" if none). Clicks the banner's "New chat" button, waits for the
        page to leave the full chat, waits until the composer is editable and its
        text stops changing (up to SUMMARY_SETTLE_SEC), then resets round_idx to 0.
        Raises RuntimeError if the button is missing or the banner is still shown.
        """
        self.ensure_running()
        old_url = self.page.url
        banner = self.page.locator(self.CONTEXT_FULL_BANNER).first
        button = banner.get_by_role("button", name=self.CONTEXT_FULL_NEW_CHAT, exact=True)
        try:
            if not await self.click_unfocused(button, timeout_ms=10000):
                raise RuntimeError("the 'New chat' button could not be clicked")
        except Exception as exc:
            raise RuntimeError(
                "ChatGPT: 'Context window full' banner has no clickable 'New chat' button."
            ) from exc
        print("[ChatGPT] Clicked 'New chat' (context window full).")

        # Give the new chat NEW_CHAT_SETTLE_SEC to open before touching the page.
        print(f"[ChatGPT] Waiting {self.NEW_CHAT_SETTLE_SEC}s for the new chat to open.")
        await asyncio.sleep(self.NEW_CHAT_SETTLE_SEC)
        if self.page.url == old_url:
            print("[ChatGPT] The page kept the full chat's address after 'New chat'; "
                  "going on (the new chat may get its address with the first message).")
        self._seen_turn_keys = set()          # a new chat: its turns are all new

        composer = await self.get_composer()

        # Wait for the summary to finish: editable, text unchanged 3 checks in a row.
        prev, stable, text = None, 0, ""
        for _ in range(self.SUMMARY_SETTLE_SEC):
            self.ensure_running()
            text = await self._composer_text(composer)
            try:
                ready = await composer.is_editable()
            except Exception:
                ready = False
            stable = stable + 1 if ready and text == prev else 0
            prev = text
            if stable >= 3:
                break
            await asyncio.sleep(1)

        if await self._context_full_visible():
            raise RuntimeError("ChatGPT: still 'Context window full' after 'New chat'.")

        self._round_loaded, self._round_idx = True, 0   # new chat: no replies yet
        print(f"[ChatGPT] New chat ready: {self.page.url}"
              + (f" (composer prefilled, {len(text)} chars)" if text else ""))
        return text

    async def _wait_context_full(self, seconds: float) -> bool:
        """
        Inputs: seconds (float) - most time to wait.
        Output: bool - True as soon as the "Context window full" banner is visible
        (_context_full_visible, checked every 0.5 s); False when it has not shown up
        after `seconds`. Never raises.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        while True:
            if await self._context_full_visible():
                return True
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(0.5)

    async def _really_resumed(self, how: str) -> bool:
        """
        Inputs: how (str) - which resume this was, for the log ("saved chat", "chat URL").
        Output: bool - True when the opened chat can be used: it shows its messages
        (ChatSession._really_resumed) AND it is not full. This avoids the resume chat
        already has new chat tab case: a resumed chat whose context window is already
        full shows the "Context window full" banner in place of a usable composer, so
        nothing can be sent in it. The banner is waited for up to RESUME_FULL_WAIT_SEC
        (it is drawn after the messages load); when it shows, the full chat's URL is
        recorded (remember_chat_url, so the delete at the end removes it too), its
        "New chat" button is clicked (_start_new_chat_from_banner) and its summary kept
        for the next prompt, and False is returned: the start-up then treats the chat
        as new - it sends the agent prompt to it and saves its ID in the resume token
        (whose "urlids" keeps the old chat), instead of sending into the full one.
        """
        if not await super()._really_resumed(how):
            return False
        if not await self._wait_context_full(self.RESUME_FULL_WAIT_SEC):
            return True
        print(f"[ChatGPT] The {how} at {self.page.url} is already full ('Context window "
              "full'): nothing can be sent in it; starting a new chat instead.")
        self.remember_chat_url(self.page.url)
        try:
            self._new_chat_summary = await self._start_new_chat_from_banner()
        except Exception as e:
            print(f"[ChatGPT] Could not start a new chat from the banner ({e}); "
                  "opening a plain new chat.")
            self._new_chat_summary = ""
            await self._open_new_chat()
        self._left_full_chat = True
        return False

    async def _resend_in_new_chat(self, prompt_text: str, why: str) -> str:
        """
        Inputs: prompt_text (str) - the prompt that did not go out; why (str) - for the
        log ("before sending", "while pasting", "after sending").
        Output: str - the reply to the prompt, sent in a NEW chat: clicks the "Context
        window full" banner's "New chat" (_start_new_chat_from_banner, which keeps the
        summary ChatGPT puts in the new composer) and calls this class's send_prompt
        once more with _retried=True. The class method is called, not self.send_prompt:
        that one is the logging wrapper (ChatSession._install_chat_logging), which
        takes only the prompt and would log the exchange twice.
        """
        print(f"[ChatGPT] 'Context window full' {why}: starting a new chat and sending "
              "the prompt there.")
        keep = await self._start_new_chat_from_banner()
        return await ChatGPTSession.send_prompt(self, prompt_text, _retried=True,
                                                _keep_text=keep)

    NEW_CHAT_URL_WAIT_SEC = 20     # after the first send in a new chat: wait for /c/<id>

    async def _note_new_chat_url(self) -> None:
        """
        Inputs: none.
        Output: None. Right after the first prompt went out in a chat opened by
        "New chat": waits up to NEW_CHAT_URL_WAIT_SEC for its /c/<id> address, then
        records it - in self.chat_urls (remember_chat_url) and, with a chat title, in
        the resume token log/<chat title>/meta.json (_save_chat_token: its "urlids"
        list gets the new id, and "urlid", the one resumed, becomes it). So a later
        resume opens the new chat, and the delete at the end deletes the old one too.
        Never raises.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.NEW_CHAT_URL_WAIT_SEC
        while not self.is_chat_url(self.page.url) and loop.time() < deadline:
            await asyncio.sleep(0.5)
        if not self.is_chat_url(self.page.url):
            print(f"[ChatGPT] The new chat has no /c/<id> address yet ({self.page.url}); "
                  "it is recorded after the reply.")
            return
        self.remember_chat_url(self.page.url)
        if self.chat_title:
            try:
                await self._save_chat_token(self.chat_title)
            except Exception as e:
                print(f"[ChatGPT] Could not save the new chat's ID: {e}")

    async def _prepare_page_for_delete(self) -> None:
        """
        Inputs: none.
        Output: None. Before a chat is deleted: a frozen tab (an error may have left
        it so) is waited for or reopened (_recover_hung_page), so the delete can
        still click through the sidebar. Never raises.
        """
        try:
            await self._recover_hung_page()
        except Exception as e:
            print(f"[ChatGPT] Page still not usable before the delete: {e}")

    async def _page_responsive(self) -> bool:
        """
        Inputs: none.
        Output: bool - True if the page runs a script and draws a frame within
        PAGE_PING_TIMEOUT_SEC; False if it is frozen (main thread busy) or throttled.
        """
        try:
            # A timer, not requestAnimationFrame: a minimized window (BACKGROUND_WINDOW)
            # draws no frames, but a frozen main thread runs no timer either.
            await asyncio.wait_for(
                self.page.evaluate("() => new Promise(r => setTimeout(() => r(1), 0))"),
                timeout=self.PAGE_PING_TIMEOUT_SEC)
            return True
        except Exception:
            return False

    async def _dump_hang_stack(self) -> None:
        """
        Inputs: none.
        Output: None. Pauses the page's running JavaScript over CDP and prints the top
        call frames (function, script URL, line), then resumes, so a frozen page shows
        which code is spinning (chatgpt.com / oaistatic = ChatGPT itself,
        chrome-extension:// = an extension). Never raises.
        """
        try:
            cdp = await self.context.new_cdp_session(self.page)
            await cdp.send("Debugger.enable")
            paused = asyncio.get_running_loop().create_future()
            cdp.on("Debugger.paused",
                   lambda e: paused.done() or paused.set_result(e))
            await cdp.send("Debugger.pause")
            event = await asyncio.wait_for(paused, timeout=10)
            for f in event["callFrames"][:15]:
                loc = f["location"]
                print(f"[Hang] {f['functionName'] or '(anonymous)'}  "
                      f"{f.get('url', '')}:{loc['lineNumber'] + 1}")
            await cdp.send("Debugger.resume")
            await cdp.detach()
        except Exception as exc:
            print(f"[Hang] Could not capture the stack: {exc}")

    async def _recover_hung_page(self) -> None:
        """
        Inputs: none.
        Output: None. If the page draws no frame: brings it to front, waits up to
        PAGE_HANG_GRACE_SEC for it to recover, and if it is still frozen prints what it
        is running (_dump_hang_stack), opens the same chat in a new tab, makes that tab
        self.page, closes the frozen one (killing its renderer) and waits for the
        composer. Raises RuntimeError if the new tab is not usable either. Only call
        while no prompt is being sent (nothing is lost by reopening the chat).
        """
        if await self._page_responsive():
            return
        await self.raise_tab()              # nothing with BACKGROUND_WINDOW

        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.PAGE_HANG_GRACE_SEC
        print("[ChatGPT] Page not responding; waiting for it to recover...")
        while loop.time() < deadline:
            if await self._page_responsive():
                print("[ChatGPT] Page recovered by itself.")
                return
            await asyncio.sleep(1)

        await self._dump_hang_stack()
        url = self.page.url
        print(f"[ChatGPT] Page frozen for {self.PAGE_HANG_GRACE_SEC}s; "
              "reopening the chat in a new tab.")
        old = self.page
        # The new tab becomes self.page BEFORE the old one closes, so the GUI's
        # browser watcher never sees a closed self.page.
        self.page = await self.context.new_page()
        try:
            await asyncio.wait_for(old.close(run_before_unload=False), timeout=10)
        except Exception:
            pass
        await self.page.goto(url, wait_until="domcontentloaded")
        await self.get_composer()
        if not await self._page_responsive():
            raise RuntimeError("ChatGPT page is still unresponsive after reopening the chat.")

    # ------------------------------------------------------------------
    # "Think" mode: composer "+" -> "Thinking", checked by the "Think" pill
    # ------------------------------------------------------------------
    async def _thinking_enabled(self, wait_sec: float = 0) -> bool:
        """
        Inputs: wait_sec (float) - most time to wait for the mode to show as on.
        Output: bool - True when the composer shows a visible "Think" pill with
        aria-pressed="true". Never raises.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_sec
        while True:
            try:
                pill = self.page.locator("button[aria-pressed='true']").filter(
                    has_text=self.THINK_PILL_RE).first
                if await pill.is_visible():
                    return True
            except Exception:
                pass
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(0.5)

    async def _click_thinking_item(self) -> bool:
        """
        Inputs: none.
        Output: bool - True when the "+" menu's "Thinking" row is already marked
        "Selected" (it is then not clicked, which could switch it off); False after
        clicking it, so the caller checks the pill. Raises RuntimeError when the "+"
        button or the row cannot be clicked, and Playwright's TimeoutError when
        they do not show up.
        """
        plus = self.page.locator(self.THINK_PLUS_SELECTOR).first
        await plus.wait_for(state="visible", timeout=5000)
        if await plus.get_attribute("aria-expanded") != "true":
            if not await self.click_unfocused(plus):
                raise RuntimeError("the '+' button could not be clicked")

        item = self.page.locator(self.THINK_MENU_ITEM_SELECTOR).filter(
            has=self.page.get_by_text(self.THINK_MENU_ITEM_TEXT, exact=True)).first
        await item.wait_for(state="visible", timeout=5000)
        if await item.get_by_text(self.THINK_MENU_SELECTED_TEXT, exact=True).count():
            await self.page.keyboard.press("Escape")      # close the menu
            return True
        if not await self.click_unfocused(item):
            raise RuntimeError("the 'Thinking' menu item could not be clicked")
        return False

    async def _ensure_thinking(self) -> bool:
        """
        Inputs: none.
        Output: bool - True when "Think" mode is on. When it is off: clicks "+" and
        "Thinking", then checks that it really is on, THINK_TRIES tries in all.
        False (with a message) when every try failed; the prompt is then sent
        without it. Never raises.
        """
        if await self._thinking_enabled():
            return True
        for attempt in range(1, self.THINK_TRIES + 1):
            try:
                selected = await self._click_thinking_item()
                if selected or await self._thinking_enabled(self.THINK_CHECK_SEC):
                    print(f"[ChatGPT] Think mode is on (try {attempt}).")
                    return True
                why = "the 'Think' button did not show as pressed"
            except Exception as e:
                why = str(e).splitlines()[0] if str(e) else type(e).__name__
            print(f"[ChatGPT] Think mode not enabled, try {attempt}/{self.THINK_TRIES}: "
                  f"{why}")
            try:                      # close a menu left open before the next try
                await self.page.keyboard.press("Escape")
                await asyncio.sleep(0.5)
            except Exception:
                pass
        print("[ChatGPT] Could not enable Think mode; sending without it.")
        return False

    async def send_prompt(self, prompt_text: str, _retried: bool = False,
                          _keep_text: str = "") -> str:
        """
        Inputs: prompt_text (str); _retried (bool, internal) - True when this call
        is the resend in a new chat after "Context window full"; _keep_text (str,
        internal) - text that new chat put in the composer (its summary), kept
        before the prompt.
        Output: str - the reply to THIS prompt. Waits for the composer and for any
        running generation to end, records the turn keys on the page, fills and
        sends the prompt, checks that it was sent, then reads the reply of the NEW
        turn (get_response with `before`) - never an older one, however many turns
        ChatGPT has unmounted. If the send fails and the "Context window full"
        banner is shown (_wait_sent raises ContextWindowFull), clicks the banner's
        "New chat" button and sends the prompt once more in the new chat.
        """
        self.ensure_running()

        # A resumed chat that was full was left for a new one (_really_resumed): the
        # summary ChatGPT put in that new chat goes in before this prompt, once.
        if not _keep_text and self._new_chat_summary:
            _keep_text, self._new_chat_summary = self._new_chat_summary, ""

        # A page frozen after the last reply would make every step below time out:
        # wait for it, or reopen the chat (nothing has been sent yet).
        await self._recover_hung_page()

        # The chat may already be full (the banner replaces the usable composer).
        if not _retried and await self._context_full_visible():
            return await self._resend_in_new_chat(prompt_text, "before sending")

        # Wait until the composer is visible and editable again (checking for a full
        # chat on every try, so this loop is not wait_composer_ready).
        composer = await self.get_composer()

        for _ in range(self.COMPOSER_READY_TIMEOUT_SEC):
            try:
                if await composer.is_visible() and await composer.is_editable():
                    break
            except Exception:
                pass
            if not _retried and await self._context_full_visible():
                return await self._resend_in_new_chat(prompt_text,
                                                      "while waiting for the composer")

            await asyncio.sleep(1)
        else:
            raise RuntimeError(
                "ChatGPT composer did not become ready for the next prompt."
            )

        # The composer is editable even while a reply is written, and ChatGPT will
        # not send then: wait for any running generation to end before filling.
        await self.wait_not_generating(self.RESPONSE_TIMEOUT_SEC * 1000)

        # The logged-out layout (UNAUTH_STATE_SELECTOR) is sent the same way, but its
        # reply is read by _get_unauth_response.
        unauth = await self._unauth_layout()

        # Think mode on before the prompt goes in (it can be off again in any chat).
        # Logged out there is no Think mode, so it is not tried (3 tries would only
        # time out before every prompt).
        if not unauth:
            await self._ensure_thinking()

        print(
            "[ChatGPT] Composer found:",
            await composer.get_attribute("id"),
        )
        print("[ChatGPT] Prompt length:", len(prompt_text))

        # round_idx is bookkeeping only (reply number in the whole chat).
        index = self.round_idx

        # Insert the complete prompt with the shared chunked paste
        # (ChatSession._insert_prompt): the composer is cleared without any key press
        # (Backspace in an empty composer froze the page) and the prompt is pasted in
        # small pieces, so ProseMirror never gets one huge transaction. After a
        # "New chat" the summary it left in the composer (if any) is kept before the
        # prompt.
        try:
            composer = await self._insert_prompt(
                composer, f"{_keep_text}\n\n{prompt_text}" if _keep_text else prompt_text)
        except RuntimeError:
            # A paste can stop landing because the chat just became full.
            if not _retried and await self._context_full_visible():
                return await self._resend_in_new_chat(prompt_text, "while pasting")
            raise
        if not _retried and await self._context_full_visible():
            return await self._resend_in_new_chat(prompt_text, "after pasting")

        print("[ChatGPT] Prompt filled.")

        # check pause (after fill, before clicking send)
        await self.pause_before_next_send(composer)

        # Turns that exist BEFORE sending: the reply must come in a turn not listed here.
        # Every turn seen earlier in this chat counts too, so an old turn ChatGPT adds
        # back while you scroll can never pass for the new one.
        before = await self._turn_keys() | self._seen_turn_keys
        # Logged out: the messages and reply Copy buttons already there, so only a
        # reply that comes after this send is taken.
        unauth_before = await self._unauth_snapshot() if unauth else None

        print(f"[ChatGPT] Sending; then waiting for reply #{index + 1}.")

        try:
            await self._wait_sent(composer, before)
        except ContextWindowFull:
            if _retried:
                raise RuntimeError(
                    "ChatGPT: context window still full after starting a new chat.")
            return await self._resend_in_new_chat(prompt_text, "after sending")
        if _retried:            # first prompt of the new chat is out: record its URL
            await self._note_new_chat_url()
        if unauth_before is not None:
            return await self._get_unauth_response(index, prompt_text, unauth_before)

        # The turn holding THIS prompt, read now while the chat is at the bottom: the
        # reply is looked for from it on, so scrolling the page by hand later cannot
        # make an older reply be copied.
        prompt_key = await self._prompt_turn_key(before)

        # As Gemini: give the stop button up to STOP_BUTTON_APPEAR_TIMEOUT_MS to show
        # up, then wait for it to go away, before looking for the reply's Copy button.
        await self.wait_not_generating(self.RESPONSE_TIMEOUT_SEC * 1000,
                                       appear_ms=self.STOP_BUTTON_APPEAR_TIMEOUT_MS)
        return await self.get_response(index, prompt_text, before=before,
                                       prompt_key=prompt_key)

    # ------------------------------------------------------------------
    # The logged-out layout: the reply comes from the form's conversationState
    # ------------------------------------------------------------------
    async def _unauth_layout(self) -> bool:
        """
        Inputs: none.
        Output: bool - True when the page is the logged-out layout (its form holds the
        conversationState input, UNAUTH_STATE_SELECTOR). Never raises.
        """
        try:
            return await self.page.locator(self.UNAUTH_STATE_SELECTOR).count() > 0
        except Exception:
            return False

    async def _unauth_messages(self) -> list[dict]:
        """
        Inputs: none.
        Output: list[dict] - the chat's messages from the logged-out form's
        conversationState input ({"id", "role", "content"} each, oldest first), read
        from the input's live value (the page updates it, not the attribute); [] when
        there is none or it cannot be parsed. Never raises.
        """
        try:
            raw = await self.page.locator(self.UNAUTH_STATE_SELECTOR).first.evaluate(
                "el => el.value")
            messages = json.loads(raw or "{}").get("messages") or []
        except Exception:
            return []
        return [m for m in messages if isinstance(m, dict)]

    async def _unauth_copy_count(self) -> int:
        """Inputs: none. Output: int - reply Copy buttons on the page (0 on errors)."""
        try:
            return await self.page.locator(self.UNAUTH_REPLY_COPY_SELECTOR).count()
        except Exception:
            return 0

    async def _unauth_snapshot(self) -> dict:
        """
        Inputs: none.
        Output: dict - {"ids": ids of the messages already in conversationState,
        "copies": reply Copy buttons already on the page}: taken right before a send,
        so the reply to it is the first one not counted here.
        """
        return {"ids": {str(m.get("id")) for m in await self._unauth_messages()},
                "copies": await self._unauth_copy_count()}

    async def _get_unauth_response(self, index: int, prompt_text: str | None,
                                   before: dict) -> str:
        """
        Inputs: index (int) - 0-based reply number (logging, round_idx); prompt_text
        (str | None) - the prompt it answers; before (dict) - _unauth_snapshot() taken
        right before the send.
        Output: str - the reply on the logged-out layout: the content of the newest
        assistant message in conversationState that was not there before, once nothing
        is generating and two reads REPLY_READ_SETTLE_SEC apart agree. When the state
        shows no new reply but a new reply Copy button appeared (and nothing is
        generating), that button is used instead (copy_with_button). Sets round_idx
        (finish_round). Raises RuntimeError when the page shows "Chat stopped
        unexpectedly", when nothing comes within RESPONSE_TIMEOUT_SEC, or when the text
        read is the prompt.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.RESPONSE_TIMEOUT_SEC
        # Let a stop button show up first, as for the signed-in layout.
        await self.wait_not_generating(self.RESPONSE_TIMEOUT_SEC * 1000,
                                       appear_ms=self.STOP_BUTTON_APPEAR_TIMEOUT_MS)
        prev, text = None, ""
        while loop.time() < deadline:
            self.ensure_running()
            try:
                if await self.page.locator(self.UNAUTH_FAILED_SELECTOR).first.is_visible():
                    raise RuntimeError("ChatGPT (logged out) shows 'Chat stopped "
                                       "unexpectedly': the reply failed.")
            except RuntimeError:
                raise
            except Exception:
                pass
            if not await self._generating():
                new = [m for m in await self._unauth_messages()
                       if m.get("role") == "assistant"
                       and str(m.get("id")) not in before["ids"]]
                content = str(new[-1].get("content") or "").strip() if new else ""
                if content and content == prev:
                    text = content
                    print(f"[ChatGPT] Reply #{index + 1} read from the logged-out page's "
                          f"state ({len(text):,} chars).")
                    break
                prev = content or None
                if not new and await self._unauth_copy_count() > before["copies"]:
                    button = self.page.locator(self.UNAUTH_REPLY_COPY_SELECTOR).last
                    text = (await self.copy_with_button(button, f"reply #{index + 1}")
                            or "").strip()
                    if text:
                        print(f"[ChatGPT] Reply #{index + 1} copied with its Copy "
                              f"button ({len(text):,} chars).")
                        break
                await asyncio.sleep(self.REPLY_READ_SETTLE_SEC)
            else:
                await asyncio.sleep(self.REPLY_POLL_SEC)
        if not text:
            raise RuntimeError(
                f"Timed out after {self.RESPONSE_TIMEOUT_SEC}s waiting for ChatGPT reply "
                f"#{index + 1} on the logged-out page (no new assistant message in "
                "conversationState and no new 'Copy response' button).")
        if self.same_as_prompt(text, prompt_text):
            raise RuntimeError(
                f"Reading ChatGPT reply #{index + 1} on the logged-out page gave back the "
                "prompt itself; check ChatGPTSession.UNAUTH_REPLY_COPY_SELECTOR.")
        self.finish_round(index)
        return text

    async def _read_reply(self, turn) -> str:
        """
        Inputs: turn (Locator) - the turn holding the reply.
        Output: str - the reply's Markdown rebuilt from the page (ChatSession.dom_markdown)
        from its body (the first REPLY_BODY_SELECTORS match in the turn), read again
        every REPLY_READ_SETTLE_SEC until two reads agree (the page finishes drawing
        the reply first), at most REPLY_READ_TRIES reads. "" when there is no body or
        nothing could be read. Never raises.
        """
        body = None
        for selector in self.REPLY_BODY_SELECTORS:
            try:
                loc = turn.locator(selector).last
                if await loc.count():
                    body = loc
                    break
            except Exception:
                continue
        if body is None:
            return ""
        prev = None
        for _ in range(self.REPLY_READ_TRIES):
            text = await self.dom_markdown(body)
            if text and text == prev:
                return text
            prev = text
            await asyncio.sleep(self.REPLY_READ_SETTLE_SEC)
        return prev or ""

    async def get_response(self, index: int | None = None,
                           prompt_text: str | None = None,
                           before: set[str] | None = None,
                           prompt_key: str | None = None) -> str:
        """
        Inputs: index (int | None) - 0-based reply number in the whole chat, used
        only for logging and round_idx (None = round_idx); prompt_text (str | None)
        - the prompt it answers, used to make sure the prompt itself was not copied;
        before (set[str] | None) - turn keys recorded before the prompt was sent
        (None = read the reply in the last turn on the page); prompt_key (str | None) -
        the turn of the prompt just sent (_prompt_turn_key): the reply is the first one
        from that turn on.
        Output: str - that reply's markdown (code fences intact): rebuilt from the page
        (_read_reply), else (nothing read, or a code box read with its toolbar,
        TOOLBAR_LEAK_RE) copied with ITS Copy button (copy_with_button); if that gives
        nothing, the page text without the toolbar lines. Waits up to
        RESPONSE_TIMEOUT_SEC for the new turn's Copy button, then for generation to end
        (no stop button visible). Sets round_idx to index + 1 (finish_round). Raises
        RuntimeError on a timeout, when nothing could be read, or when the text read
        is the prompt.
        """
        self.ensure_running()

        if index is None:
            index = self.round_idx

        if before is not None:
            copy_button = await self._wait_new_reply(before, self.RESPONSE_TIMEOUT_SEC * 1000,
                                                     prompt_key)
        else:
            copy_button = self.page.locator(self.TURN_SELECTOR).last.locator(
                self.REPLY_COPY_SELECTOR).first
            await copy_button.wait_for(state="attached",
                                       timeout=self.RESPONSE_TIMEOUT_SEC * 1000)

        print(f"[ChatGPT] Reply #{index + 1} is there.")
        await self.wait_not_generating(self.RESPONSE_TIMEOUT_SEC * 1000)

        # 1. Read the reply from the page (fast, no clicks, no clipboard, no focus):
        #    its Markdown rebuilt from the rendered reply, code blocks fenced exactly.
        turn = copy_button.locator(f"xpath=ancestor::*[@{self.TURN_KEY_ATTR}][1]")
        text = (await self._read_reply(turn)).strip()
        leaked = bool(self.TOOLBAR_LEAK_RE.search(text))
        if text and not leaked:
            print(f"[ChatGPT] Reply #{index + 1} read from the page ({len(text):,} chars).")
        else:
            # 2. Fallback: its Copy button (ChatGPT's own Markdown, via the copy capture).
            why = ("has a code box read with its toolbar (it may be cut off)" if leaked
                   else "could not be read from the page")
            print(f"[ChatGPT] Reply #{index + 1} {why}; using its Copy button.")
            copied = await self.copy_with_button(copy_button, f"reply #{index + 1}")
            if not copied and leaked:
                print("[ChatGPT] The Copy button gave nothing; using the page text "
                      "without the toolbar lines (code may be incomplete).")
            text = copied or self.TOOLBAR_LEAK_RE.sub(r"\1\2\n", text)

        if not text:
            raise RuntimeError(
                f"Could not read reply #{index + 1}: not from the page, and its Copy "
                f"button gave nothing ({await self.clipboard_debug()})."
            )
        if self.same_as_prompt(text, prompt_text):
            raise RuntimeError(
                f"The '{self.REPLY_COPY_LABEL}' button copied your own prompt, not "
                "ChatGPT's reply: set ChatGPTSession.REPLY_COPY_LABEL to the label of "
                "the Copy button under ChatGPT's replies."
            )

        self.finish_round(index)
        return text

    async def _resume_chat(self, chat_title: str) -> bool:
        """
        Inputs: chat_title (str).
        Output: bool - as ChatSession._resume_chat, but False at once when the chat
        just opened (from a URL) was full and has been replaced by a new one
        (_really_resumed): the saved, full chat is not gone back to.
        """
        if self._left_full_chat:
            print(f"[ChatGPT] Not resuming '{chat_title}': its chat is full; "
                  "using the new chat.")
            return False
        return await super()._resume_chat(chat_title)


    # ------------------------------------------------------------------
    # Chat deletion (sidebar: "Chat actions" -> Delete -> confirm)
    # ------------------------------------------------------------------
    # The chat list in the left sidebar only shows the newest chats and loads older
    # ones as it is scrolled, so a chat further down is not in the page at first.
    # While looking for the chat to delete, the mouse is moved onto the sidebar and
    # the list is scrolled down step by step for at most SIDEBAR_SCROLL_TIMEOUT_SEC.
    SIDEBAR_SCROLL_TIMEOUT_SEC = 30
    SIDEBAR_SCROLL_STEP_PX = 600        # mouse-wheel distance per step
    SIDEBAR_SCROLL_PAUSE_SEC = 0.4      # wait after each step (older chats load)
    # The sidebar itself (the first visible one is used) and its "open" button for a
    # collapsed sidebar. Unverified guesses apart from "nav".
    SIDEBAR_SELECTORS = [
        "nav[aria-label='Chat history']",
        "#stage-slideover-sidebar nav",
        "nav",
    ]
    SIDEBAR_OPEN_BUTTONS = [
        "button[aria-label='Open sidebar']",
        "button[data-testid='open-sidebar-button']",
    ]

    async def _sidebar_box(self) -> dict | None:
        """
        Inputs: none.
        Output: dict | None - the bounding box {x, y, width, height} of the first
        visible SIDEBAR_SELECTORS element; when none is visible, the sidebar is
        opened with a SIDEBAR_OPEN_BUTTONS button (if there is one) and looked for
        again. None when no sidebar can be found. Never raises.
        """
        for attempt in range(2):
            for selector in self.SIDEBAR_SELECTORS:
                try:
                    loc = self.page.locator(selector).first
                    if await loc.count() and await loc.is_visible():
                        box = await loc.bounding_box()
                        if box and box["width"] > 0 and box["height"] > 0:
                            return box
                except Exception:
                    continue
            if attempt:
                break
            for selector in self.SIDEBAR_OPEN_BUTTONS:
                try:
                    button = self.page.locator(selector).first
                    if await button.count() and await button.is_visible():
                        print("[ChatGPT] Sidebar is closed; opening it.")
                        await button.click()
                        await self.page.wait_for_timeout(800)
                        break
                except Exception:
                    continue
        return None

    async def _find_sidebar_chat(self, chat_item, conversation_id: str) -> None:
        """
        Inputs: chat_item (Locator) - the chat's sidebar entry; conversation_id (str) -
        for the log and the error.
        Output: None once chat_item is visible (scrolled into view). If it is not
        visible at once: moves the mouse onto the middle of the left sidebar
        (_sidebar_box) and scrolls it down with the mouse wheel,
        SIDEBAR_SCROLL_STEP_PX per step and SIDEBAR_SCROLL_PAUSE_SEC apart, checking
        after every step, for at most SIDEBAR_SCROLL_TIMEOUT_SEC. Raises
        RuntimeError when the chat is still not found then (or no sidebar exists).
        """
        async def visible() -> bool:
            """Inputs: none. Output: bool - chat_item is in the page and visible."""
            try:
                if await chat_item.count() and await chat_item.is_visible():
                    await chat_item.scroll_into_view_if_needed(timeout=3000)
                    return True
            except Exception:
                pass
            return False

        if await visible():
            return

        box = await self._sidebar_box()
        if box is None:
            raise RuntimeError(
                "The ChatGPT sidebar was not found (closed or a changed layout), so "
                f"conversation {conversation_id} could not be looked for in it.")
        if await visible():                  # opening the sidebar may have shown it
            return

        x = box["x"] + box["width"] / 2
        y = box["y"] + box["height"] / 2
        await self.page.mouse.move(x, y)
        print(f"[ChatGPT] Conversation {conversation_id} not in view; scrolling the "
              f"sidebar down for up to {self.SIDEBAR_SCROLL_TIMEOUT_SEC}s.")

        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.SIDEBAR_SCROLL_TIMEOUT_SEC
        steps = 0
        while loop.time() < deadline:
            self.ensure_running()
            await self.page.mouse.move(x, y)  # keep the wheel over the sidebar
            await self.page.mouse.wheel(0, self.SIDEBAR_SCROLL_STEP_PX)
            steps += 1
            await asyncio.sleep(self.SIDEBAR_SCROLL_PAUSE_SEC)
            if await visible():
                print(f"[ChatGPT] Found conversation {conversation_id} in the sidebar "
                      f"after {steps} scroll step(s).")
                return

        raise RuntimeError(
            "The current conversation was not found in the ChatGPT sidebar after "
            f"scrolling it for {self.SIDEBAR_SCROLL_TIMEOUT_SEC}s. "
            f"Conversation ID: {conversation_id}")

    async def delete_current_chat_from_recents(self) -> None:
        """
        Inputs: none.
        Output: None on success. Deletes the open ChatGPT conversation through the
        sidebar: finds its entry (_find_sidebar_chat: scrolls the sidebar down for
        up to SIDEBAR_SCROLL_TIMEOUT_SEC when it is not in view), opens its
        "Chat actions" menu, clicks "Delete" and the confirm button, then waits
        until no link to it is left. Raises RuntimeError if the conversation cannot
        be identified, a step fails, or it is still listed after 20 s.
        """
        page = self.page

        # 1. Identify the current conversation from the URL.
        conversation_id = self._current_chat_id()
        conversation_key = f"chatgpt:conversation:{conversation_id}"

        print(
            "[ChatGPT] Preparing to delete conversation "
            f"{conversation_id} from Recents."
        )

        # 2. Locate the exact conversation in the sidebar (scrolling it if needed).
        chat_item = page.locator(
            "[data-sidebar-chatgpt-conversation-key="
            f'"{conversation_key}"'
            "]"
        ).first

        await self._find_sidebar_chat(chat_item, conversation_id)

        # 3. Open the conversation's three-dot menu.
        try:
            try:                    # shows the row's menu button; not needed for the JS click
                await chat_item.hover(force=True, timeout=5000)
            except Exception:
                pass

            menu_button = chat_item.get_by_role(
                "button",
                name="Chat actions",
                exact=True,
            )

            await menu_button.wait_for(
                state="attached",
                timeout=5000,
            )

            if not await self.click_unfocused(menu_button):
                raise RuntimeError("the Chat actions button could not be clicked")

        except Exception as exc:
            raise RuntimeError(
                "Could not open the Chat actions menu for conversation "
                f"{conversation_id}."
            ) from exc

        # 4. Click Delete in the context menu.
        try:
            delete_item = page.get_by_role(
                "menuitem",
                name="Delete",
                exact=True,
            )

            await delete_item.wait_for(
                state="visible",
                timeout=5000,
            )

            if not await self.click_unfocused(delete_item):
                raise RuntimeError("the Delete item could not be clicked")

        except Exception as exc:
            raise RuntimeError(
                "Could not locate or click Delete in the conversation menu."
            ) from exc

        # 5. Confirm deletion in the confirmation dialog.
        try:
            confirm_button = page.locator(
                "[data-testid='delete-conversation-confirm-button']"
            ).first

            if await confirm_button.count() == 0:
                dialog = page.locator(
                    "[role='dialog'], [role='alertdialog']"
                ).last

                await dialog.wait_for(
                    state="visible",
                    timeout=5000,
                )

                confirm_button = dialog.get_by_role(
                    "button",
                    name=re.compile(r"^\s*delete", re.I),
                ).last

            await confirm_button.wait_for(
                state="visible",
                timeout=5000,
            )

            if not await self.click_unfocused(confirm_button):
                raise RuntimeError("the confirm button could not be clicked")

        except Exception as exc:
            raise RuntimeError(
                "Could not confirm deletion of conversation "
                f"{conversation_id}. Check the browser state. Cause: {exc}"
            ) from exc

        # 6. Verify that the conversation disappears from Recents. "$=" also matches
        #    project chats, whose links are /g/<project>/c/<id>.
        await self._wait_link_gone(f"a[href$='/c/{conversation_id}']", conversation_id)



    # --------------------------
    # sync project
    # --------------------------
    SUPPORTS_PROJECT_FILES = True
    PROJECT_FILE_EXTS = ChatSession.TEXT_PROJECT_EXTS

    # Verified from the project page HTML.
    PROJECT_SIDEBAR_ROW = "[data-app-action-sidebar-project-row]"
    PROJECT_SOURCES_TAB = "[role='tab'][id$='-sources-tab']"
    PROJECT_SOURCES = "section[data-chatgpt-file-drop-target='true']"
    PROJECT_UPLOAD_INPUT = "section[data-chatgpt-file-drop-target='true'] input[type='file']"
    PROJECT_FILE_ROW = "section[data-chatgpt-file-drop-target='true'] ul > li"

    # TODO: unverified (the Actions menu was closed in the HTML).
    PROJECT_MENU_DELETE = re.compile(r"delete|remove", re.I)
    PROJECT_CONFIRM = re.compile(r"^(delete|remove|confirm)", re.I)

    async def _open_project_files(self, project_url):
        """
        Inputs: project_url (str|None) - e.g.
        https://chatgpt.com/p/abcd1234/project?tab=sources, a project URL
        without the tab, the project's sidebar label ("coding"), or None
        for the current page.
        Output: None. Opens the project and makes the Sources tab active.
        """
        self.ensure_running()

        if project_url and project_url.startswith("http"):
            if "tab=sources" not in project_url:
                sep = "&" if "?" in project_url else "?"
                project_url = f"{project_url}{sep}tab=sources"
            await self.page.goto(project_url, wait_until="domcontentloaded")
        elif project_url:
            row = self.page.locator(
                f"{self.PROJECT_SIDEBAR_ROW}"
                f"[data-app-action-sidebar-project-label={project_url!r}]"
            ).first
            await row.wait_for(state="visible", timeout=10000)
            await row.click()

        tab = self.page.locator(self.PROJECT_SOURCES_TAB).first
        await tab.wait_for(state="visible", timeout=15000)
        if await tab.get_attribute("aria-selected") != "true":
            await tab.click()

        await self.page.locator(self.PROJECT_SOURCES).first.wait_for(
            state="attached", timeout=10000
        )
        await self.page.wait_for_timeout(800)

    async def _upload_project_files(self, items):
        """
        Inputs: items - (remote_name, local_path) pairs.
        Output: None. Sets the files on the Sources section's hidden file
        input under their flat names (_upload_payload).
        """
        upload = self.page.locator(self.PROJECT_UPLOAD_INPUT).first
        await upload.wait_for(state="attached", timeout=5000)
        await upload.set_input_files(self._upload_payload(items))
        await asyncio.sleep(2 + len(items))

    async def _list_project_files(self):
        """
        Inputs: none.
        Output: list[str] - exact filenames (the title attribute) in the
        Sources list; duplicates appear once per copy.
        """
        return await self.page.locator(
            f"{self.PROJECT_FILE_ROW} div[title]"
        ).evaluate_all("els => els.map(e => e.getAttribute('title'))")

    async def _delete_project_file(self, name):
        """
        Inputs: name (str) - exact remote filename.
        Output: None. Deletes every copy of that file via its Actions menu.
        The menu-item and confirm selectors are unverified guesses.
        """
        for _ in range(10):  # cap, in case a delete fails
            row = self.page.locator(
                f"{self.PROJECT_FILE_ROW}:has(div[title={name!r}])"
            ).first
            if await row.count() == 0:
                break

            await row.hover()
            await row.get_by_role(
                "button", name=f"Actions for {name}", exact=True
            ).click()
            await self.page.get_by_role(
                "menuitem", name=self.PROJECT_MENU_DELETE
            ).first.click()

            try:  # confirm dialog, if one appears
                await self.page.get_by_role(
                    "button", name=self.PROJECT_CONFIRM
                ).last.click(timeout=2000)
            except Exception:
                pass

            await self.page.wait_for_timeout(800)
