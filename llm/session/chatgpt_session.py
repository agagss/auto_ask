import ast
import asyncio
import json
import re
import subprocess
import sys
from abc import ABC, abstractmethod
from pathlib import Path
from time import sleep
from playwright.async_api import async_playwright
import asyncio
from urllib.parse import urlparse
from llm.session.llm_session import ChatSession


class ContextWindowFull(RuntimeError):
    """
    Inputs: message (str).
    Output: exception raised when a send failed and ChatGPT shows the
    "Context window full" banner instead (see ChatGPTSession._wait_sent).
    """


class ChatGPTSession(ChatSession):
    BASE_URL = "https://chatgpt.com"

    COMPOSER_READY_TIMEOUT_SEC = 60    # wait for composer before sending
    NEW_TURN_TIMEOUT_SEC = 60          # wait for proof that the prompt was sent
    STOP_BUTTON_APPEAR_TIMEOUT_MS = 10000   # after sending: wait for the stop button to show up (as Gemini)
    RESPONSE_TIMEOUT_MS = 900000            # wait for the reply (its Copy button) to appear
    SEND_RETRY_DELAY_SEC = 1.5         # wait after clicking Send before falling back to Enter
    FILL_TIMEOUT_MS = 8000             # fill() normally takes well under a second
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

    STOP_BUTTON_SELECTORS = [
        "button[data-testid='stop-button']",
        "#composer-submit-button[aria-label*='Stop' i]",
        "button[data-composer-submit][aria-label*='Stop' i]",
        "button[aria-label*='Stop generating' i]",
        "button[aria-label*='Stop streaming' i]",
        "button[aria-label*='Stop answering' i]",
    ]
    # Marks the assistant's part of a turn (the reply, never your prompt).
    ASSISTANT_SELECTOR = "[data-message-author-role='assistant']"
    USER_SELECTOR = "[data-message-author-role='user']"
    REPLY_STABLE_CHECKS = 4      # identical reads (REPLY_POLL_SEC apart) = reply finished

    # The Copy button under one reply (one per finished reply). Your own prompt's
    # button is labelled "Copy message", so the exact label never matches it. Copy
    # buttons INSIDE a reply's text (code blocks, tables) are excluded, so only the
    # one in the reply's action bar counts.
    REPLY_COPY_LABEL = "Copy"
    REPLY_COPY_EXCLUDE = ("pre", "code", ".markdown", ".prose")
    REPLY_COPY_SELECTOR = (f"button[aria-label='{REPLY_COPY_LABEL}']"
                           f":not(:is({', '.join(REPLY_COPY_EXCLUDE)}) *)")

    COPY_BUTTON_SELECTORS = [
        "button[aria-label='Copy']",
        "button[aria-label='Copy response']",
        "button[data-testid='copy-turn-action-button']",
    ]

    # One element per prompt+reply turn. ChatGPT virtualizes the transcript: turns
    # scrolled off screen are removed from the DOM, so the NUMBER of turns or Copy
    # buttons on the page is not the number of replies in the chat. A turn is
    # therefore found by its data-turn-key (new key = new turn), never by position.
    TURN_SELECTOR = "[data-turn-key]"
    TURN_KEY_ATTR = "data-turn-key"

    MESSAGE_SELECTOR = "[data-turn-key], li[data-message-role]"   # kept for reference
    # Any message turn of an open chat (ChatSession._chat_has_history): a saved chat
    # that shows none of these was deleted or not found.
    HISTORY_SELECTOR = (f"{MESSAGE_SELECTOR}, [data-message-author-role], "
                        f"button[aria-label='Copy message'], {REPLY_COPY_SELECTOR}")
    TURN_SELECTORS = [
        "[data-turn-key]",          # logged in
        "li[data-message-role]",    # logged out
    ]

    # "Context window full" banner (<aside role=status>) shown when a send fails
    # because the chat is too long, and its "New chat" button (looked up inside the
    # banner, so the sidebar's own "New chat" link is never clicked).
    CONTEXT_FULL_BANNER = "[role='status']:has(h3:text-is('Context window full'))"
    CONTEXT_FULL_NEW_CHAT = "New chat"
    NEW_CHAT_URL_TIMEOUT_MS = 60000   # wait for "New chat" to leave the full chat
    SUMMARY_SETTLE_SEC = 120          # wait for the new chat's summary to finish

    # Extra switches for the persistent Chrome: a background / covered tab must keep
    # drawing frames, or every Playwright action check (fill, click) waits until it
    # times out.
    CHROME_EXTRA_ARGS = (
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
        "--disable-backgrounding-occluded-windows",
    )

    def __init__(
        self,
        headless: bool = False,
        login_to_chatgpt: bool = False,
        profile_dir: str | Path | None = None,
        debug_port: int = 9222,
        agent_skill: str | None = None,
        chat_title: str | None = None,
    ):
        super().__init__(
            headless=headless,
            agent_skill=agent_skill,
            chat_title=chat_title,
        )

        self.login_to_chatgpt = login_to_chatgpt

        self.profile_dir = (
            Path(profile_dir)
            if profile_dir
            else Path.home()
            / ".config"
            / "playwright-chrome"
        )

        self.debug_port = debug_port
        self.chrome_process = None

    async def _initialize_provider(self):
        """
        Inputs: none.
        Output: None. Starts Playwright and opens ChatGPT: persistent Chrome over
        CDP when login_to_chatgpt, else a fresh Chromium; both honour self.headless.
        """

        await self.open_browser(
            login=self.login_to_chatgpt,
            host="chatgpt.com",
            tag="ChatGPT",
            extra_args=self.CHROME_EXTRA_ARGS,
        )

        print("[ChatGPT] Navigating to ChatGPT...")

        await self.page.goto(
            "https://chatgpt.com",
            wait_until="domcontentloaded",
        )

        if self.login_to_chatgpt:
            await self._wait_for_login()

        print("[ChatGPT] Session active.")

    # Shown only to logged-out visitors (the "Log in" button selector is unverified).
    LOGGED_OUT_SELECTORS = [
        "form[data-logged-out]",
        "button[data-testid='login-button']",
    ]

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

    async def get_composer(self):
        self.ensure_running()

        last_error = None

        for selector in self.COMPOSER_SELECTORS:
            try:
                locator = self.page.locator(selector).first

                await locator.wait_for(
                    state="visible",
                    timeout=5000,
                )

                print(
                    f"[ChatGPT] Composer found: {selector}"
                )

                return locator

            except Exception as exc:
                last_error = exc

        raise RuntimeError(
            "ChatGPT composer not found. "
            f"Current URL: {self.page.url}. "
            f"Last error: {last_error}"
        )

    async def _composer_text(self, composer) -> str:
        """
        Inputs: composer (Locator) - the message composer (contenteditable or textarea).
        Output: str - the text still in it, stripped ("" if it cannot be read).
        """
        try:
            return (await composer.evaluate(
                "e => (e.value !== undefined ? e.value : e.innerText) || ''")).strip()
        except Exception:
            return ""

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
        return {k for k in keys if k}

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

    async def _find_new_reply_button(self, before: set[str]):
        """
        Inputs: before (set[str]) - turn keys recorded before the prompt was sent.
        Output: Locator | None - the reply Copy button of a NEW, finished assistant
        turn, or None. Only turns BELOW the lowest-placed turn of `before` count: an
        old turn ChatGPT re-mounts after scrolling comes back above it, so its key
        (missing from `before`) is never taken for the new reply. A turn without an
        assistant message that holds your own message is skipped (a turn with no
        author marker at all still counts, so a layout without
        data-message-author-role works). If several new turns qualify (the prompt
        went out twice), the last one wins.
        """
        try:
            keys = await self.page.locator(self.TURN_SELECTOR).evaluate_all(
                f"els => els.map(e => e.getAttribute('{self.TURN_KEY_ATTR}'))")
        except Exception:
            return None
        last_old = max((i for i, k in enumerate(keys) if k in before), default=-1)
        found = None
        for key in keys[last_old + 1:]:       # DOM order: only below the old turns
            if not key or key in before:
                continue
            turn = self._turn(key)
            try:
                if (await turn.locator(self.USER_SELECTOR).count()
                        and not await turn.locator(self.ASSISTANT_SELECTOR).count()):
                    continue                  # your prompt only, no reply yet
                btn = turn.locator(self.REPLY_COPY_SELECTOR)
                if await btn.count():
                    found = btn.first
            except Exception:
                pass
        return found

    async def _wait_new_reply(self, before: set[str], timeout_ms: int):
        """
        Inputs: before (set[str]) - turn keys recorded before sending;
        timeout_ms (int) - most time to wait.
        Output: Locator - the Copy button of the new reply, once it exists (ChatGPT
        only shows it when the reply is finished). Raises RuntimeError on timeout.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_ms / 1000
        while loop.time() < deadline:
            self.ensure_running()
            btn = await self._find_new_reply_button(before)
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
        Output: None once the prompt was clearly sent: a stop button shows, the
        composer is empty, or a new turn exists. While the send has NOT succeeded,
        raises ContextWindowFull as soon as the "Context window full" banner shows
        (the send failed because the chat is full). Raises RuntimeError after
        NEW_TURN_TIMEOUT_SEC (the prompt is still in the composer).
        """
        for _ in range(self.NEW_TURN_TIMEOUT_SEC * 2):
            self.ensure_running()
            if (await self._generating() or not await self._composer_text(composer)
                    or await self._new_turn_keys(before)):
                return
            # Not sent (yet): is it because the context window is full?
            if await self._context_full_visible():
                raise ContextWindowFull(
                    "ChatGPT: send failed, 'Context window full' banner shown.")
            await asyncio.sleep(0.5)
        raise RuntimeError("ChatGPT prompt was not sent (it is still in the composer).")

    async def _submit(self, composer, before: set[str]) -> None:
        """
        Inputs: composer (Locator) - filled composer; before (set[str]) - turn keys
        recorded before sending.
        Output: None. Clicks Send; presses Enter only if, after SEND_RETRY_DELAY_SEC,
        the prompt is still in the composer and nothing started - so the prompt is
        never sent twice.
        """
        send_button = self.page.locator(self.SEND_BUTTON_SELECTORS[0]).first
        clicked = False
        try:
            await send_button.wait_for(state="visible", timeout=5000)
            if await send_button.is_enabled():
                await send_button.click()
                clicked = True
        except Exception:
            pass

        if clicked:
            await asyncio.sleep(self.SEND_RETRY_DELAY_SEC)
            if (await self._generating() or not await self._composer_text(composer)
                    or await self._new_turn_keys(before)):
                return

        await composer.press("Enter")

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
            await button.click(timeout=10000)
        except Exception as exc:
            raise RuntimeError(
                "ChatGPT: 'Context window full' banner has no clickable 'New chat' button."
            ) from exc
        print("[ChatGPT] Clicked 'New chat' (context window full).")

        try:
            await self.page.wait_for_url(lambda u: u != old_url,
                                         timeout=self.NEW_CHAT_URL_TIMEOUT_MS)
        except Exception:
            pass  # the new chat may keep its URL until the first message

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

    async def _page_responsive(self) -> bool:
        """
        Inputs: none.
        Output: bool - True if the page runs a script and draws a frame within
        PAGE_PING_TIMEOUT_SEC; False if it is frozen (main thread busy) or throttled.
        """
        try:
            await asyncio.wait_for(
                self.page.evaluate(
                    "() => new Promise(r => requestAnimationFrame(() => r(1)))"),
                timeout=self.PAGE_PING_TIMEOUT_SEC)
            return True
        except Exception:
            return False

    async def _composer_state(self, composer) -> str:
        """
        Inputs: composer (Locator).
        Output: str - why the composer may not be fillable: tab visibility / focus,
        contenteditable, aria-disabled / inert ancestors, open dialogs. Never raises
        (gives up after PAGE_PING_TIMEOUT_SEC on a frozen page).
        """
        script = ("e => JSON.stringify({"
                  "visibility: document.visibilityState,"
                  "hasFocus: document.hasFocus(),"
                  "contentEditable: e.isContentEditable,"
                  "ariaDisabled: !!e.closest('[aria-disabled=\"true\"]'),"
                  "inert: !!e.closest('[inert]'),"
                  "dialogs: document.querySelectorAll('[role=dialog],[role=alertdialog]').length"
                  "})")
        try:
            return await asyncio.wait_for(composer.evaluate(script),
                                          timeout=self.PAGE_PING_TIMEOUT_SEC)
        except asyncio.TimeoutError:
            return "(page frozen: no answer)"
        except Exception as exc:
            return f"(state unreadable: {exc})"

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
        try:
            await asyncio.wait_for(self.page.bring_to_front(), timeout=5)
        except Exception:
            pass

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

    async def _insert_prompt(self, composer, prompt_text: str):
        """
        Inputs: composer (Locator) - the message composer; prompt_text (str).
        Output: Locator - the composer that now holds the prompt (a new one when the
        chat had to be reopened). fill() focuses the composer and replaces whatever is
        in it, so no click / Ctrl+A / Backspace is sent (Backspace in an empty ChatGPT
        composer froze the page). If fill() stalls: a frozen page is recovered
        (_recover_hung_page) and filled again; otherwise the text is typed with
        keyboard.insert_text (CDP Input.insertText, no frame-based checks). Raises
        RuntimeError if the composer then does not hold the prompt.
        """
        try:
            await composer.fill(prompt_text, timeout=self.FILL_TIMEOUT_MS)
            return composer
        except Exception as exc:
            print(f"[ChatGPT] fill() stalled ({type(exc).__name__}); composer state: "
                  f"{await self._composer_state(composer)}.")

        if not await self._page_responsive():
            await self._recover_hung_page()
            composer = await self.get_composer()
            try:
                await composer.fill(prompt_text, timeout=self.FILL_TIMEOUT_MS)
                return composer
            except Exception as exc:
                print(f"[ChatGPT] fill() stalled again after reopening the chat "
                      f"({type(exc).__name__}).")

        print("[ChatGPT] Typing the prompt with insert_text instead.")
        await self.page.bring_to_front()
        await composer.evaluate("e => e.focus()")
        if await self._composer_text(composer):          # clear only what is there
            await self.page.keyboard.press("Control+A")
            await self.page.keyboard.press("Delete")
        await self.page.keyboard.insert_text(prompt_text)

        got = len("".join((await self._composer_text(composer)).split()))
        want = len("".join(prompt_text.split()))
        if not got or got < 0.9 * want:
            raise RuntimeError(
                f"Prompt was not inserted into the ChatGPT composer ({got}/{want} "
                f"chars). State: {await self._composer_state(composer)}")
        return composer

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

        # A page frozen after the last reply would make every step below time out:
        # wait for it, or reopen the chat (nothing has been sent yet).
        await self._recover_hung_page()

        # Wait until the composer is visible and editable again.
        composer = await self.get_composer()

        for _ in range(self.COMPOSER_READY_TIMEOUT_SEC):
            try:
                if await composer.is_visible() and await composer.is_editable():
                    break
            except Exception:
                pass

            await asyncio.sleep(1)
        else:
            raise RuntimeError(
                "ChatGPT composer did not become ready for the next prompt."
            )

        # The composer is editable even while a reply is written, and ChatGPT will
        # not send then: wait for any running generation to end before filling.
        await self.wait_not_generating(self.RESPONSE_TIMEOUT_MS)

        print(
            "[ChatGPT] Composer found:",
            await composer.get_attribute("id"),
        )
        print("[ChatGPT] Prompt length:", len(prompt_text))

        # round_idx is bookkeeping only (reply number in the whole chat).
        index = self.round_idx

        # Insert the complete prompt. fill() focuses the composer and replaces what is
        # in it, so no click / Ctrl+A / Backspace (Backspace in an empty composer froze
        # the page); see _insert_prompt for the fallbacks. After a "New chat" the
        # summary it left in the composer (if any) is kept before the prompt.
        composer = await self._insert_prompt(
            composer, f"{_keep_text}\n\n{prompt_text}" if _keep_text else prompt_text)

        print("[ChatGPT] Prompt filled.")

        # check pause (after fill, before clicking send)
        await self.pause_before_next_send(composer)

        # Turns that exist BEFORE sending: the reply must come in a turn not listed here.
        before = await self._turn_keys()

        await self._submit(composer, before)

        print(f"[ChatGPT] Prompt submitted; waiting for reply #{index + 1}.")

        try:
            await self._wait_sent(composer, before)
        except ContextWindowFull:
            if _retried:
                raise RuntimeError(
                    "ChatGPT: context window still full after starting a new chat.")
            print("[ChatGPT] Send failed: 'Context window full'. Starting a new chat.")
            keep = await self._start_new_chat_from_banner()
            return await self.send_prompt(prompt_text, _retried=True, _keep_text=keep)

        # As Gemini: give the stop button up to STOP_BUTTON_APPEAR_TIMEOUT_MS to show
        # up, then wait for it to go away, before looking for the reply's Copy button.
        await self.wait_not_generating(self.RESPONSE_TIMEOUT_MS,
                                       appear_ms=self.STOP_BUTTON_APPEAR_TIMEOUT_MS)
        return await self.get_response(index, prompt_text, before=before)

    async def _wait_text_stable(self, selector, checks=4, interval=0.5, max_loops=120):
        """
        Inputs: selector (str) - locator for message turns; checks (int) - identical
                reads in a row needed; interval (float) - seconds between reads;
                max_loops (int) - cap on reads (120 x 0.5 s = 60 s max).
        Output: None. Returns once the last turn's text stops changing (or the cap is hit).
        """
        prev, stable = None, 0
        for _ in range(max_loops):
            try:
                loc = self.page.locator(selector)
                if await loc.count():
                    text = await loc.last.inner_text()
                    stable = stable + 1 if text and text == prev else 0
                    prev = text
                    if stable >= checks:
                        return
            except Exception:
                pass
            await asyncio.sleep(interval)

    async def _wait_reply_stable(self, copy_button, max_wait_sec: int = 120) -> None:
        """
        Inputs: copy_button (Locator) - the reply's Copy button; max_wait_sec (int) -
        most time to wait.
        Output: None. Returns once the text of the turn holding copy_button has not
        changed for REPLY_STABLE_CHECKS reads in a row (REPLY_POLL_SEC apart), so a
        reply is never copied half-written even if no stop button is detected.
        Returns after max_wait_sec at most (prints a warning).
        """
        turn = copy_button.locator(f"xpath=ancestor::*[@{self.TURN_KEY_ATTR}][1]")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max_wait_sec
        prev, stable = None, 0
        while loop.time() < deadline:
            self.ensure_running()
            try:
                text = await turn.inner_text()
            except Exception:
                text = None
            stable = stable + 1 if text and text == prev else 0
            prev = text
            if stable >= self.REPLY_STABLE_CHECKS:
                return
            await asyncio.sleep(self.REPLY_POLL_SEC)
        print(f"[ChatGPT] Reply text still changing after {max_wait_sec}s; copying anyway.")

    async def _recopy_if_still_writing(self, copy_button, text: str, index: int,
                                       tries: int = 3) -> str:
        """
        Inputs: copy_button (Locator) - the reply's Copy button; text (str) - what it
        copied; index (int) - 0-based reply number (for the log); tries (int) - most
        re-copies.
        Output: str - the reply text, copied again after the reply really finished
        when, right after the copy, ChatGPT is still generating or the reply's turn
        text keeps changing; else `text` unchanged.
        """
        turn = copy_button.locator(f"xpath=ancestor::*[@{self.TURN_KEY_ATTR}][1]")
        for attempt in range(tries):
            try:
                before_txt = await turn.inner_text()
                await asyncio.sleep(1.5)
                changed = await turn.inner_text() != before_txt
            except Exception:
                changed = False
            if not changed and not await self._generating():
                return text
            print(f"[ChatGPT] Reply #{index + 1} was still being written when copied; "
                  f"waiting and copying again ({attempt + 1}/{tries}).")
            await self.wait_not_generating(self.RESPONSE_TIMEOUT_MS)
            await self._wait_reply_stable(copy_button)
            await self.page.evaluate("navigator.clipboard.writeText('')")
            await copy_button.click(force=True)
            for _ in range(50):
                clip = (await self.page.evaluate("navigator.clipboard.readText()")).strip()
                if clip:
                    text = clip
                    break
                await asyncio.sleep(0.1)
        return text

    async def get_response(self, index: int | None = None,
                           prompt_text: str | None = None,
                           before: set[str] | None = None) -> str:
        """
        Inputs: index (int | None) - 0-based reply number in the whole chat, used
        only for logging and round_idx (None = round_idx); prompt_text (str | None)
        - the prompt it answers, used to make sure the prompt itself was not copied;
        before (set[str] | None) - turn keys recorded before the prompt was sent
        (None = read the reply in the last turn on the page).
        Output: str - that reply's markdown (code fences intact), copied with ITS
        Copy button. Waits up to RESPONSE_TIMEOUT_MS for the new turn's Copy button,
        then for generation to end (no stop button visible) and the reply's
        text to stop changing; after copying, copies again if the reply turns out
        to be still written (_recopy_if_still_writing). Sets round_idx to index + 1
        (finish_round). Raises RuntimeError on a timeout, an empty clipboard, or
        when the copied text is the prompt.
        """
        self.ensure_running()

        if index is None:
            index = self.round_idx

        if before is not None:
            copy_button = await self._wait_new_reply(before, self.RESPONSE_TIMEOUT_MS)
        else:
            copy_button = self.page.locator(self.TURN_SELECTOR).last.locator(
                self.REPLY_COPY_SELECTOR).first
            await copy_button.wait_for(state="attached",
                                       timeout=self.RESPONSE_TIMEOUT_MS)

        print(f"[ChatGPT] Reply #{index + 1} is there.")
        await self.wait_not_generating(self.RESPONSE_TIMEOUT_MS)
        # Text-stability wait commented out: the reply's Copy button only appears once
        # the reply is finished, and the stop button is gone at this point.
        # await self._wait_reply_stable(copy_button)

        await self.page.context.grant_permissions(
            [
                "clipboard-read",
                "clipboard-write",
            ]
        )

        await self.page.evaluate(
            "navigator.clipboard.writeText('')"
        )

        try:
            await copy_button.scroll_into_view_if_needed(timeout=5000)
            await copy_button.hover(timeout=5000)
        except Exception:
            pass
        # Let the page finish rendering the reply before copying (COPY_SETTLE_SEC).
        await self.settle_before_copy(f"reply #{index + 1}")
        await copy_button.click(force=True)

        text = ""
        for _ in range(50):
            text = (await self.page.evaluate(
                "navigator.clipboard.readText()"
            )).strip()

            if text:
                break

            await asyncio.sleep(0.1)

        if not text:
            raise RuntimeError(
                f"Clicked the Copy button of reply #{index + 1}, "
                "but the clipboard stayed empty."
            )
        # Re-copy check commented out (it re-read the reply's text right after copying).
        # text = await self._recopy_if_still_writing(copy_button, text, index)
        if self.same_as_prompt(text, prompt_text):
            raise RuntimeError(
                f"The '{self.REPLY_COPY_LABEL}' button copied your own prompt, not "
                "ChatGPT's reply: set ChatGPTSession.REPLY_COPY_LABEL to the label of "
                "the Copy button under ChatGPT's replies."
            )

        self.finish_round(index)
        return text

    async def ensure_chat(self, chat_title: str) -> bool:
        self.ensure_running()

        if not await self.is_logged_in():
            return True

        print(f"[ChatGPT] Looking for chat: '{chat_title}'")

        chat = self.page.locator(
            f"a[data-sidebar-item='true'][aria-label={chat_title!r}]"
        )

        for i in range(await chat.count()):
            candidate = chat.nth(i)

            if await candidate.is_visible():
                print(
                    f"[ChatGPT] Resuming chat: '{chat_title}'"
                )

                await candidate.click()
                await self.page.wait_for_timeout(500)

                return True

        print(
            f"[ChatGPT] Chat '{chat_title}' not found."
        )
        print(
            "[ChatGPT] Using the current new chat."
        )

        return True

    async def _resume_chat(self, chat_title: str) -> bool:
        self.ensure_running()

        meta_file = Path("log") / chat_title / "meta.json"

        if not meta_file.exists():
            print(
                f"[ChatGPT] No saved chat found for '{chat_title}'."
            )
            return False

        try:
            with open(meta_file, "r", encoding="utf-8") as f:
                meta = json.load(f)

            urlid = meta.get("urlid")

            if not urlid:
                print(
                    f"[ChatGPT] No conversation ID found for "
                    f"'{chat_title}'."
                )
                return False

            url = f"https://chatgpt.com/c/{urlid}"

            print(
                f"[ChatGPT] Resuming chat '{chat_title}': {url}"
            )

            await self.page.goto(url)
            await self.page.wait_for_load_state("domcontentloaded")
            # Give a deleted chat time to redirect away (see CHECK_REDIRECT_TIMEOUT_MS).
            await self.page.wait_for_timeout(self.CHECK_REDIRECT_TIMEOUT_MS)

            if f"/c/{urlid}" in self.page.url:
                print(
                    f"[ChatGPT] Chat '{chat_title}' resumed."
                )
                return True

            print(
                f"[ChatGPT] Saved chat '{chat_title}' "
                f"is no longer valid."
            )
            return False

        except (OSError, json.JSONDecodeError) as e:
            print(
                f"[ChatGPT] Could not resume chat '{chat_title}': {e}"
            )
            return False

    async def _save_chat_token(self, chat_title: str) -> bool:
        self.ensure_running()

        current_url = self.page.url

        if "/c/" not in current_url:
            print("[ChatGPT] No conversation ID in current URL.")
            return False

        urlid = current_url.split("/c/", 1)[1].split("/", 1)[0]

        if not urlid:
            print("[ChatGPT] Could not determine conversation ID.")
            return False

        meta_dir = Path("log") / chat_title
        meta_file = meta_dir / "meta.json"

        try:
            meta_dir.mkdir(parents=True, exist_ok=True)

            meta = {}
            if meta_file.exists():
                try:
                    with open(meta_file, "r", encoding="utf-8") as f:
                        meta = json.load(f)
                except json.JSONDecodeError:
                    pass

            meta["urlid"] = urlid
            meta["round_idx"] = self.round_idx

            with open(meta_file, "w", encoding="utf-8") as f:
                json.dump(meta, f, indent=4)

            print(
                f"[ChatGPT] Saved chat '{chat_title}' "
                f"with ID '{urlid}'."
            )
            return True

        except OSError as e:
            print(f"[ChatGPT] Could not save chat token: {e}")
            return False

    async def stop(self):
        """
        Stop ChatGPT and its Chrome process.
        """

        await super().stop()

        if self.chrome_process:
            try:
                self.chrome_process.terminate()
            except Exception:
                pass

            self.chrome_process = None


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

    def _current_conversation_id(self) -> str:
        """
        Inputs: none (uses self.page.url).
        Output: str - the conversation ID of the open chat, the part after "/c/"
        (works for normal chats, /c/<id>, and project chats, /g/<project>/c/<id>).
        Raises RuntimeError when the URL is not a conversation URL.
        """
        current_url = self.page.url
        path_parts = urlparse(current_url).path.strip("/").split("/")

        if len(path_parts) < 2 or path_parts[-2] != "c" or not path_parts[-1]:
            raise RuntimeError(
                "Cannot delete the current conversation: "
                f"the current URL is not a conversation URL: {current_url}"
            )
        return path_parts[-1]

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
        conversation_id = self._current_conversation_id()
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
            await chat_item.hover()

            menu_button = chat_item.get_by_role(
                "button",
                name="Chat actions",
                exact=True,
            )

            await menu_button.wait_for(
                state="visible",
                timeout=5000,
            )

            await menu_button.click()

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

            await delete_item.click()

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

            await confirm_button.click()

        except Exception as exc:
            raise RuntimeError(
                "Could not confirm deletion of conversation "
                f"{conversation_id}. Check the browser state. Cause: {exc}"
            ) from exc

        # 6. Verify that the conversation disappears from Recents. "$=" also matches
        #    project chats, whose links are /g/<project>/c/<id>.
        for _ in range(40):
            try:
                remaining = page.locator(
                    f"a[href$='/c/{conversation_id}']"
                )

                if await remaining.count() == 0:
                    print(
                        "[ChatGPT] Successfully deleted conversation "
                        f"{conversation_id} from Recents."
                    )
                    return

            except Exception:
                pass

            await asyncio.sleep(0.5)

        raise RuntimeError(
            "Deletion was requested, but the conversation could not be "
            f"verified as removed from Recents: {conversation_id}"
        )



    # --------------------------
    # sync project
    # --------------------------
    SUPPORTS_PROJECT_FILES = True
    PROJECT_FILE_EXTS = (
        ".py", ".txt", ".md", ".json", ".csv", ".tex", ".cs", ".js",
        ".java", ".go", ".rs", ".c", ".cpp", ".h", ".pdf",
    )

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
        input under their flat names, MIME type guessed from the extension.
        """
        import mimetypes

        payload = [
            {
                "name": n,
                "mimeType": mimetypes.guess_type(n)[0] or "text/plain",
                "buffer": p.read_bytes(),
            }
            for n, p in items
        ]
        upload = self.page.locator(self.PROJECT_UPLOAD_INPUT).first
        await upload.wait_for(state="attached", timeout=5000)
        await upload.set_input_files(payload)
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
