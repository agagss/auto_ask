import asyncio
import json
import mimetypes
import re
import shutil
import subprocess
import tempfile

from pathlib import Path
from urllib.parse import urlparse

from llm.session.llm_session import ChatSession


class GeminiSession(ChatSession):

    BASE_URL = "https://gemini.google.com"

    COMPOSER_READY_TIMEOUT_SEC = 60
    NEW_TURN_TIMEOUT_SEC = 300              # wait for the reply to the sent prompt to start
    STOP_BUTTON_APPEAR_TIMEOUT_MS = 10000   # wait for the stop button to show up
    RESPONSE_TIMEOUT_MS = 900000            # wait for the stop button to go away (reply done)

    # --------------------------------------------------
    # Selectors
    # --------------------------------------------------

    # The prompt box, from the supplied HTML: <rich-textarea> holds the Quill editor
    # div.ql-editor (contenteditable, role=textbox, aria-label "Enter a prompt for
    # Gemini") AND a hidden div.ql-clipboard that is contenteditable too - so a bare
    # 'rich-textarea div[contenteditable]' can pick the hidden one. Most specific
    # first; get_composer only takes visible matches.
    COMPOSER_SELECTORS = [
        'rich-textarea div.ql-editor[contenteditable="true"]',
        'div.ql-editor[contenteditable="true"][role="textbox"]',
        'div[contenteditable="true"][aria-label*="prompt" i]',
        'div[contenteditable="true"][role="textbox"]',
    ]

    # From the supplied HTML: div[data-test-id="send-button-container"] >
    # gem-icon-button.send-button > button[aria-label="Send message"]. The container
    # only shows (class "has-input") once Gemini's editor has registered the text.
    SEND_BUTTON_SELECTORS = [
        '[data-test-id="send-button-container"] button[aria-label="Send message"]',
        'gem-icon-button.send-button button',
        'button[aria-label="Send message"]',
        'button[aria-label="Send"]',
        'button[data-test-id="send-button"]',
    ]

    # One element per prompt sent in the chat (counted to see that a send went out).
    USER_TURN_SELECTOR = 'user-query'

    SEND_BUTTON_WAIT_MS = 4000     # wait for an enabled, visible Send button
    SEND_CONFIRM_SEC = 6           # wait for a send to show (new turn / empty box / Stop)
    SEND_ATTEMPTS = 3              # tries before giving up (each one checked first)

    STOP_BUTTON_SELECTORS = [
        'button[aria-label*="Stop"]',
        '[data-test-id="stop-button"]',
        'button[data-test-id="stop-button"]',
    ]

    # Based on the HTML supplied.
    COPY_BUTTON_SELECTORS = [
        'copy-button button[aria-label="Copy"]',
    ]

    CODE_BLOCK_SELECTOR = 'code[data-test-id="code-content"]'

    CODE_COPY_BUTTON = (
        'gem-icon-button[data-test-id="gem-copy-button"] button'
    )

    CODE_DOWNLOAD_BUTTON = (
        'gem-icon-button[aria-label="Download code"] button'
    )

    REGENERATE_BUTTON = '[data-test-id="regenerate-button"]'

    MORE_OPTIONS_BUTTON = '[data-test-id="more-menu-button"]'

    # One element per reply, in chat order: reply number k is the k-th one.
    RESPONSE_SELECTOR = 'model-response'

    # Any message turn of an open chat (ChatSession._chat_has_history): a saved chat
    # that shows none of these was deleted or not found.
    HISTORY_SELECTOR = 'model-response, user-query'

    # --------------------------------------------------
    # Login detection (is_logged_in)
    # --------------------------------------------------
    # Signed in = the page has the account button: the account picture at the top
    # right links to the account menu (accounts.google.com/SignOutOptions), in every
    # interface language. A signed-out page (it still shows the chat box) has no such
    # link. Same test as document.querySelector(ACCOUNT_BUTTON_SELECTOR) in DevTools.
    ACCOUNT_BUTTON_SELECTOR = 'a[href*="accounts.google.com/SignOutOptions"]'

    # --------------------------------------------------
    # Chat deletion selectors (sidebar "Recent")
    # --------------------------------------------------

    # Unverified against captured HTML: data-test-id selectors are tried
    # first, then role/label fallbacks. Validate against your Gemini UI.
    SIDEBAR_TOGGLE_SELECTORS = [
        'button[data-test-id="side-nav-menu-button"]',
        'button[aria-label="Main menu"]',
    ]

    CHAT_ACTIONS_BUTTON = 'button[data-test-id="actions-menu-button"]'

    CHAT_DELETE_ITEM = 'button[data-test-id="delete-button"]'

    CHAT_DELETE_CONFIRM = 'button[data-test-id="confirm-button"]'

    # --------------------------------------------------
    # Notebook / Sources selectors
    # --------------------------------------------------

    NOTEBOOK_SELECTOR = 'a[href^="/notebook/"]'
    NOTEBOOK_TITLE_SELECTOR = ".title-text"

    SOURCES_PANEL_SELECTOR = "project-create-sources"

    UPLOAD_MENU_SELECTOR = (
        '[data-test-id="bot-uploader-button"]'
    )

    UPLOAD_LOCAL_SELECTOR = (
        'button[aria-label^="Upload files"]'
    )

    UPLOAD_TRIGGER_SELECTOR = (
        '[data-test-id="hidden-local-file-upload-button"]'
    )

    DRIVE_UPLOAD_SELECTOR = (
        '[data-test-id="uploader-drive-button"]'
    )

    WEBSITE_UPLOAD_SELECTOR = (
        '[data-test-id="website-uploader-button"]'
    )

    COPIED_TEXT_UPLOAD_SELECTOR = (
        '[data-test-id="copied-text-button"]'
    )

    FILES_AREA_SELECTOR = ".files-preview-area"

    CLOSE_SOURCES_SELECTOR = 'button[aria-label="Close"]'

    # --------------------------------------------------
    # Attachment chip selectors
    # --------------------------------------------------

    ATTACHMENT_CHIP_SELECTOR = "mat-basic-chip"

    # --------------------------------------------------
    # Supported Notebook file extensions
    # --------------------------------------------------

    # This is a configurable allowlist, not a guarantee
    # that Google accepts every format in every account.
    SUPPORTED_FILE_EXTENSIONS = {
        ".pdf",
        ".docx",
        ".txt",
        ".md",
        ".csv",
        ".pptx",
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".mp3",
        ".wav",
    }

    SUPPORTS_PROJECT_FILES = True

    PROJECT_FILE_EXTS = (
        ".pdf",
        ".docx",
        ".txt",
        ".md",
        ".csv",
        ".pptx",
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".mp3",
        ".wav",
        ".py",
        ".js",
        ".json",
        ".html",
        ".css",
        ".java",
        ".cpp",
        ".c",
        ".h",
        ".cs",
        ".go",
        ".rs",
        ".sql",
        ".xml",
        ".yaml",
        ".yml",
        ".toml",
        ".sh",
        ".bat",
    )

    # --------------------------------------------------
    # Initialization
    # --------------------------------------------------

    def __init__(
        self,
        headless: bool = False,
        login_to_gemini: bool = False,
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

        # Keep the original parameter name for compatibility
        # with code that previously instantiated ChatGPTSession.
        self.login_to_gemini = login_to_gemini

        self.profile_dir = (
            Path(profile_dir)
            if profile_dir
            else Path.home()
            / ".config"
            / "playwright-gemini"
        )

        self.debug_port = debug_port

        self.chrome_process = None

        self.playwright = None
        self.browser = None
        self.context = None
        self.page = None

        # The last is_logged_in() result printed, so a changed state is logged once.
        self._login_reason: str | None = None

    # --------------------------------------------------
    # Browser initialization
    # --------------------------------------------------

    async def _initialize_provider(self):

        """
        Inputs: none.
        Output: None. Starts Playwright and opens Gemini: persistent Chrome over
        CDP when login_to_gemini, else a fresh Chromium; both honour self.headless.
        """

        await self.open_browser(
            login=self.login_to_gemini,
            host="gemini.google.com",
            tag="Gemini",
        )

        print("[Gemini] Navigating to Gemini...")

        await self.page.goto(
            self.BASE_URL,
            wait_until="domcontentloaded",
        )

        if self.login_to_gemini:
            await self._wait_for_login()

        print("[Gemini] Session initialized.")

    # --------------------------------------------------
    # Login detection
    # --------------------------------------------------

    async def is_logged_in(self) -> bool:
        """
        Inputs: none.
        Output: bool - True when the page holds the account button
        (ACCOUNT_BUTTON_SELECTOR, the DOM equivalent of
        document.querySelector('a[href*="accounts.google.com/SignOutOptions"]') !== null);
        False otherwise, also while the page is loading or cannot be read. Prints the
        result whenever it changes, so the log shows why a run is still waiting for a
        sign-in. Raises RuntimeError when the session is not running (ensure_running).
        """
        self.ensure_running()

        try:
            found = await self.page.locator(self.ACCOUNT_BUTTON_SELECTOR).count() > 0
        except Exception:
            found = False

        reason = ("signed in (account button found)" if found
                  else "no account button on the page yet (signed out, or still loading)")
        if reason != self._login_reason:
            self._login_reason = reason
            print(f"[Gemini] Login check: {reason}")
        return found

    # --------------------------------------------------
    # Composer
    # --------------------------------------------------

    # Seconds get_composer keeps looking for the prompt box (all COMPOSER_SELECTORS in
    # turn), e.g. while the page re-renders after a long fill() stalled.
    COMPOSER_FIND_SEC = 30

    async def get_composer(self):
        """
        Inputs: none.
        Output: Locator - the visible Gemini prompt box: the last VISIBLE match of the
        first COMPOSER_SELECTORS entry that has one (hidden matches such as Quill's
        div.ql-clipboard are skipped). All selectors are tried in turn, again and
        again, for up to COMPOSER_FIND_SEC (the tab is brought to the front after the
        first round). Raises RuntimeError with the URL and the last error when none
        shows up, or as soon as the session stops.
        """
        self.ensure_running()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.COMPOSER_FIND_SEC
        last_error = None
        rounds = 0
        while True:
            for selector in self.COMPOSER_SELECTORS:
                try:
                    # ">> visible=true" keeps only visible matches, so .last can never be
                    # a hidden contenteditable that wait_for(visible) would wait on forever.
                    locator = self.page.locator(f"{selector} >> visible=true").last
                    await locator.wait_for(state="visible", timeout=1000)
                    print(f"[Gemini] Composer found: {selector}")
                    return locator
                except Exception as exc:
                    last_error = exc
            rounds += 1
            self.ensure_running()
            if loop.time() >= deadline:
                break
            if rounds == 1:
                print("[Gemini] Composer not visible yet; still looking "
                      f"(up to {self.COMPOSER_FIND_SEC}s).")
                try:
                    await self.page.bring_to_front()
                except Exception:
                    pass
            await asyncio.sleep(0.5)

        raise RuntimeError(
            "Gemini composer not found. "
            f"Current URL: {self.page.url}. "
            f"Last error: {last_error}"
        )

    # --------------------------------------------------
    # Submit (click Send, checked)
    # --------------------------------------------------

    async def _send_button(self, timeout_ms: int):
        """
        Inputs: timeout_ms (int) - how long to look.
        Output: Locator | None - the last VISIBLE, enabled Send button of the first
        SEND_BUTTON_SELECTORS entry that has one (aria-disabled="true" counts as
        disabled), or None when none shows up in time.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_ms / 1000
        while True:
            self.ensure_running()
            for selector in self.SEND_BUTTON_SELECTORS:
                try:
                    button = self.page.locator(f"{selector} >> visible=true").last
                    if (await button.count()
                            and await button.get_attribute("aria-disabled") != "true"
                            and await button.is_enabled()):
                        return button
                except Exception:
                    continue
            if loop.time() >= deadline:
                return None
            await asyncio.sleep(0.25)

    async def _nudge_composer(self, composer) -> None:
        """
        Inputs: composer (Locator) - the prompt box holding the prompt.
        Output: None. Types a space and deletes it again with real key presses at the
        end of the text, so Gemini's editor (Quill / Angular) registers text that
        fill() put in without key events - that is what makes the Send button
        appear. The prompt is left unchanged. Errors are ignored.
        """
        try:
            await composer.focus()
            await self.page.keyboard.press("Control+End")
            await self.page.keyboard.type(" ")
            await self.page.keyboard.press("Backspace")
            await asyncio.sleep(0.3)
        except Exception:
            pass

    async def _was_sent(self, turns_before: int, composer) -> bool:
        """
        Inputs: turns_before (int) - USER_TURN_SELECTOR count before the send;
        composer (Locator) - the prompt box.
        Output: bool - True when, within SEND_CONFIRM_SEC, the prompt went out: a new
        user turn appeared, a Stop button showed up, or the prompt box emptied.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.SEND_CONFIRM_SEC
        while True:
            self.ensure_running()
            if await self._count(self.USER_TURN_SELECTOR) > turns_before:
                return True
            if await self._generating():
                return True
            if not await self._composer_text(composer):
                return True
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(0.25)

    async def _submit_prompt(self, composer) -> str:
        """
        Inputs: composer (Locator) - the prompt box, already holding the prompt.
        Output: str - how it was sent ("click", "js click" or "Enter"). Each attempt:
        find an enabled Send button (_send_button; if there is none, nudge the editor
        with real key presses first, _nudge_composer, and look again), click it
        (a script click if the normal click is blocked), else press Enter; then check
        it really went out (_was_sent) before trying again, so a prompt is never sent
        twice. Raises RuntimeError after SEND_ATTEMPTS failed attempts.
        """
        turns_before = await self._count(self.USER_TURN_SELECTOR)

        for attempt in range(1, self.SEND_ATTEMPTS + 1):
            button = await self._send_button(self.SEND_BUTTON_WAIT_MS)
            if button is None:
                print("[Gemini] No enabled Send button yet; nudging the editor.")
                await self._nudge_composer(composer)
                button = await self._send_button(self.SEND_BUTTON_WAIT_MS)

            how = None
            if button is not None:
                try:
                    await button.click(timeout=5000)
                    how = "click"
                except Exception:
                    try:
                        await button.evaluate("b => b.click()")
                        how = "js click"
                    except Exception:
                        how = None
            if how is None:
                await composer.press("Enter")
                how = "Enter"

            if await self._was_sent(turns_before, composer):
                print(f"[Gemini] Prompt sent ({how}).")
                return how

            print(f"[Gemini] Send attempt {attempt}/{self.SEND_ATTEMPTS} ({how}) did "
                  "not go out; retrying.")
            await self._nudge_composer(composer)

        raise RuntimeError(
            f"Gemini did not send the prompt after {self.SEND_ATTEMPTS} attempts: the "
            "Send button never became clickable and Enter did nothing. "
            f"Current URL: {self.page.url}"
        )

    # --------------------------------------------------
    # Send prompt
    # --------------------------------------------------

    async def send_prompt(
        self,
        prompt_text: str,
    ) -> str:
        """
        Inputs: prompt_text (str).
        Output: str - Gemini's reply to THIS prompt. Picks the reply's index first
        (reply_slot: round_idx, checked against the page), sends, waits up to
        NEW_TURN_TIMEOUT_SEC for that reply to appear, then reads exactly that
        reply (get_response).
        """

        self.ensure_running()

        composer = await self.get_composer()

        for _ in range(self.COMPOSER_READY_TIMEOUT_SEC):

            try:

                if (
                    await composer.is_visible()
                    and await composer.is_editable()
                ):
                    break

            except Exception:
                pass

            await asyncio.sleep(1)

        else:

            raise RuntimeError(
                "Gemini composer did not become ready."
            )

        print(
            "[Gemini] Prompt length:",
            len(prompt_text),
        )

        # The reply to this prompt is reply number index + 1 on the page.
        index = await self.reply_slot(self.RESPONSE_SELECTOR, "reply")

        # fill() focuses the composer and replaces what is in it, so no
        # click / Ctrl+A / Backspace is needed.
        composer = await self._insert_prompt(composer, prompt_text)

        current_text = await composer.inner_text()

        if not current_text.strip():

            raise RuntimeError(
                "Prompt was not inserted into Gemini composer."
            )

        # Preserve the ChatSession pause functionality.
        await self.pause_before_next_send(composer)

        await self._submit_prompt(composer)

        print(f"[Gemini] Prompt submitted; waiting for reply #{index + 1}.")

        # Wait for this prompt's reply to appear.
        try:
            await self.wait_nth(self.RESPONSE_SELECTOR, index,
                                self.NEW_TURN_TIMEOUT_SEC * 1000, "the Gemini reply")
        except RuntimeError as exc:
            raise RuntimeError(
                f"Gemini prompt was not sent. No new response appeared: {exc}"
            ) from exc

        return await self.get_response(index, prompt_text)

    # --------------------------------------------------
    # Wait for generation completion
    # --------------------------------------------------

    async def _wait_for_response(self, response=None):
        """
        Inputs: response (Locator | None) - the reply to wait for (None = the last
        one on the page).
        Output: None. Waits for the stop button to appear (up to
        STOP_BUTTON_APPEAR_TIMEOUT_MS) and go away (up to RESPONSE_TIMEOUT_MS). (The
        wait for the reply's text to stop changing is commented out.)
        """

        await self.wait_not_generating(self.RESPONSE_TIMEOUT_MS,
                                       appear_ms=self.STOP_BUTTON_APPEAR_TIMEOUT_MS)

        if response is None:
            response = self.page.locator(self.RESPONSE_SELECTOR).last

        # Text-stability wait commented out: the stop button going away already
        # means the reply is finished (get_response then waits 1 s more).
        # # Wait until this response's text stabilizes.
        # previous_text = None
        # stable_count = 0
        #
        # for _ in range(120):
        #
        #     try:
        #
        #         if await response.count():
        #
        #             text = await response.inner_text()
        #
        #             if text and text == previous_text:
        #
        #                 stable_count += 1
        #
        #             else:
        #
        #                 stable_count = 0
        #                 previous_text = text
        #
        #             if stable_count >= 4:
        #                 return
        #
        #     except Exception:
        #         pass
        #
        #     await asyncio.sleep(0.5)

    # --------------------------------------------------
    # Get response
    # --------------------------------------------------

    async def get_response(self, index: int | None = None,
                           prompt_text: str | None = None) -> str:
        """
        Inputs: index (int | None) - 0-based index of the reply to read (None = the
        newest one); prompt_text (str | None) - the prompt it answers, used to make
        sure the prompt itself was not copied.
        Output: str - that reply, copied with ITS Copy button (clipboard), else its
        page text. Sets round_idx to index + 1 (finish_round). Raises RuntimeError
        when it cannot be read or the prompt came back instead.
        """

        self.ensure_running()

        if index is None:
            index = max(await self._count(self.RESPONSE_SELECTOR) - 1, 0)

        response = await self.wait_nth(self.RESPONSE_SELECTOR, index,
                                       self.RESPONSE_TIMEOUT_MS, "the Gemini reply")

        await self._wait_for_response(response)
        print(f"[Gemini] Reply #{index + 1} finished.")

        # Allow Angular to finish rendering.
        await asyncio.sleep(1)

        text = ""
        is_last = await self._count(self.RESPONSE_SELECTOR) == index + 1

        # Preferred method: copy this response to the clipboard with its own button
        # (the page's last Copy button only when this is the newest response).
        try:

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
                await response.scroll_into_view_if_needed(timeout=5000)
                await response.hover()
            except Exception:
                pass

            candidates = []
            for selector in self.COPY_BUTTON_SELECTORS:
                candidates.append(response.locator(selector).last)
                if is_last:
                    candidates.append(self.page.locator(selector).last)

            for button in candidates:

                try:

                    await button.wait_for(
                        state="visible",
                        timeout=5000,
                    )

                    await self.settle_before_copy(f"reply #{index + 1}")
                    await button.click(force=True)

                    for _ in range(50):

                        clip = (await self.page.evaluate(
                            "navigator.clipboard.readText()"
                        )).strip()

                        if clip:
                            text = clip
                            break

                        await asyncio.sleep(0.1)

                    if text:
                        break

                except Exception:
                    continue

        except Exception as exc:

            print(
                "[Gemini] Clipboard extraction failed:",
                exc,
            )

        # Fallback: extract this response from the DOM.
        if not text:
            text = (await response.inner_text()).strip()

        if not text:
            raise RuntimeError(
                f"Could not extract Gemini response #{index + 1}."
            )

        if self.same_as_prompt(text, prompt_text):
            raise RuntimeError(
                f"Reading Gemini reply #{index + 1} gave back the prompt itself; "
                "check GeminiSession.RESPONSE_SELECTOR."
            )

        self.finish_round(index)
        return text

    # --------------------------------------------------
    # Code blocks
    # --------------------------------------------------

    async def get_code_blocks(self) -> list[str]:

        self.ensure_running()

        blocks = self.page.locator(
            self.CODE_BLOCK_SELECTOR
        )

        count = await blocks.count()

        result = []

        for i in range(count):

            text = await blocks.nth(i).inner_text()

            result.append(text)

        return result

    async def get_code_block_count(self) -> int:

        return await self.page.locator(
            self.CODE_BLOCK_SELECTOR
        ).count()

    async def copy_code_block(
        self,
        index: int = -1,
    ) -> str:

        self.ensure_running()

        blocks = self.page.locator(
            self.CODE_BLOCK_SELECTOR
        )

        count = await blocks.count()

        if count == 0:

            raise RuntimeError(
                "No Gemini code blocks found."
            )

        if index < 0:
            index = count + index

        if index < 0 or index >= count:

            raise IndexError(
                "Invalid code block index."
            )

        block = blocks.nth(index)

        # Locate the surrounding code container.
        container = block.locator(
            "xpath=ancestor::*[.//gem-icon-button[@data-test-id='gem-copy-button']][1]"
        )

        copy_button = container.locator(
            self.CODE_COPY_BUTTON
        ).first

        if await copy_button.count() == 0:

            raise RuntimeError(
                "Code block copy button not found."
            )

        await self.page.context.grant_permissions(
            [
                "clipboard-read",
                "clipboard-write",
            ]
        )

        await self.page.evaluate(
            "navigator.clipboard.writeText('')"
        )

        await copy_button.click()

        for _ in range(50):

            text = await self.page.evaluate(
                "navigator.clipboard.readText()"
            )

            if text.strip():
                return text

            await asyncio.sleep(0.1)

        return await block.inner_text()

    # --------------------------------------------------
    # Chat management
    # --------------------------------------------------

    async def ensure_chat(
        self,
        chat_title: str,
    ) -> bool:

        self.ensure_running()

        if not await self.is_logged_in():
            return True

        print(
            f"[Gemini] Looking for chat: '{chat_title}'"
        )

        # Gemini chats are generally under /app/.
        chats = self.page.locator(
            'a[href^="/app/"]'
        )

        for i in range(await chats.count()):

            candidate = chats.nth(i)

            try:

                text = await candidate.inner_text()

                if text.strip() == chat_title:

                    if await candidate.is_visible():

                        await candidate.click()

                        await self.page.wait_for_timeout(
                            1000
                        )

                        return True

            except Exception:
                continue

        print(
            f"[Gemini] Chat '{chat_title}' not found."
        )

        return True

    async def _resume_chat(
        self,
        chat_title: str,
    ) -> bool:

        self.ensure_running()

        meta_file = (
            Path("log")
            / chat_title
            / "meta.json"
        )

        if not meta_file.exists():
            return False

        try:

            with open(
                meta_file,
                "r",
                encoding="utf-8",
            ) as f:

                meta = json.load(f)

            urlid = meta.get("urlid")

            if not urlid:
                return False

            kind = meta.get("kind", "chat")

            if kind == "notebook":

                url = (
                    f"{self.BASE_URL}/notebook/{urlid}"
                )

            else:

                url = (
                    f"{self.BASE_URL}/app/{urlid}"
                )

            print(
                f"[Gemini] Resuming {kind}: {url}"
            )

            await self.page.goto(
                url,
                wait_until="domcontentloaded",
            )

            # Give a deleted chat time to redirect away (see CHECK_REDIRECT_TIMEOUT_MS).
            await self.page.wait_for_timeout(self.CHECK_REDIRECT_TIMEOUT_MS)

            if urlid in self.page.url:
                return True

            return False

        except (
            OSError,
            json.JSONDecodeError,
        ) as exc:

            print(
                f"[Gemini] Could not resume chat: {exc}"
            )

            return False

    async def _save_chat_token(
        self,
        chat_title: str,
    ) -> bool:

        self.ensure_running()

        current_url = self.page.url

        parsed = urlparse(current_url)

        parts = parsed.path.strip("/").split("/")

        if len(parts) < 2:
            return False

        if parts[0] == "app":

            urlid = parts[1]
            kind = "chat"

        elif parts[0] == "notebook":

            urlid = parts[1]
            kind = "notebook"

        else:

            print(
                "[Gemini] No chat or Notebook ID in URL."
            )

            return False

        meta_dir = Path("log") / chat_title
        meta_file = meta_dir / "meta.json"

        try:

            meta_dir.mkdir(
                parents=True,
                exist_ok=True,
            )

            meta = {}

            if meta_file.exists():

                try:

                    with open(
                        meta_file,
                        "r",
                        encoding="utf-8",
                    ) as f:

                        meta = json.load(f)

                except json.JSONDecodeError:
                    pass

            meta["urlid"] = urlid
            meta["kind"] = kind
            meta["round_idx"] = self.round_idx

            with open(
                meta_file,
                "w",
                encoding="utf-8",
            ) as f:

                json.dump(
                    meta,
                    f,
                    indent=4,
                )

            print(
                f"[Gemini] Saved {kind} ID: {urlid}"
            )

            return True

        except OSError as exc:

            print(
                f"[Gemini] Could not save ID: {exc}"
            )

            return False

    # --------------------------------------------------
    # Delete chat
    # --------------------------------------------------

    def _current_conversation_id(self) -> str:

        """
        Inputs: none.
        Output: str - the conversation id from the current URL
        (gemini.google.com/app/<id>, also /u/<n>/app/<id>).
        Raises RuntimeError if the page is not a conversation.
        """

        parts = urlparse(self.page.url).path.strip("/").split("/")

        if "app" in parts:

            i = parts.index("app")

            if i + 1 < len(parts) and parts[i + 1]:
                return parts[i + 1]

        raise RuntimeError(
            "Cannot delete the current conversation: "
            f"the current URL is not a conversation URL: {self.page.url}"
        )

    async def _first_visible(
        self,
        candidates,
        timeout_ms: int = 5000,
    ):

        """
        Inputs: candidates (list[Locator]) - tried in order on every poll;
        timeout_ms (int) - how long to keep polling.
        Output: Locator | None - the first visible match (its .first), or
        None if none became visible in time. Never raises.
        """

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_ms / 1000

        while True:

            for locator in candidates:

                try:

                    if (
                        await locator.count()
                        and await locator.first.is_visible()
                    ):
                        return locator.first

                except Exception:
                    continue

            if loop.time() >= deadline:
                return None

            await asyncio.sleep(0.25)

    async def delete_current_chat_from_recents(self) -> None:

        """
        Inputs: none.
        Output: None on success. Deletes the open Gemini conversation via
        its sidebar actions menu (opens the sidebar first if collapsed),
        then confirms the dialog. Raises RuntimeError if the conversation
        can't be identified, deleted, or verified as gone from the sidebar.
        The selectors are unverified; see the class constants.
        """

        self.ensure_running()

        page = self.page

        # 1. Identify the conversation (/app/<id>).
        conversation_id = self._current_conversation_id()

        print(
            f"[Gemini] Preparing to delete conversation {conversation_id}."
        )

        link_selector = f'a[href$="/app/{conversation_id}"]'

        # 2. Find it in the sidebar; open the sidebar if it is collapsed.
        chat_link = await self._first_visible(
            [page.locator(link_selector)],
            timeout_ms=5000,
        )

        if chat_link is None:

            toggle = await self._first_visible(
                [page.locator(s) for s in self.SIDEBAR_TOGGLE_SELECTORS],
                timeout_ms=3000,
            )

            if toggle is not None:

                try:
                    await toggle.click()
                except Exception:
                    pass

            chat_link = await self._first_visible(
                [page.locator(link_selector)],
                timeout_ms=10000,
            )

        if chat_link is None:

            raise RuntimeError(
                "The current conversation was not found in the Gemini sidebar. "
                f"Conversation ID: {conversation_id}"
            )

        # 3. Open its actions menu (shown on hover).
        try:

            await chat_link.hover()

        except Exception:
            pass

        actions_pattern = re.compile(r"more|options|actions", re.I)

        menu_button = await self._first_visible(
            [
                chat_link.locator(self.CHAT_ACTIONS_BUTTON),
                chat_link.locator("xpath=..").locator(self.CHAT_ACTIONS_BUTTON),
                chat_link.locator(
                    "xpath=ancestor::*[.//button[@data-test-id='actions-menu-button']][1]"
                ).locator(self.CHAT_ACTIONS_BUTTON),
                chat_link.locator("xpath=..").get_by_role(
                    "button", name=actions_pattern
                ),
            ],
            timeout_ms=5000,
        )

        if menu_button is None:

            raise RuntimeError(
                "Could not find the actions menu for conversation "
                f"{conversation_id}."
            )

        await menu_button.click()

        # 4. Click Delete in the menu.
        delete_item = await self._first_visible(
            [
                page.locator(self.CHAT_DELETE_ITEM),
                page.get_by_role(
                    "menuitem", name=re.compile(r"^\s*delete", re.I)
                ),
            ],
            timeout_ms=5000,
        )

        if delete_item is None:

            await page.keyboard.press("Escape")

            raise RuntimeError(
                "Could not locate Delete in the conversation menu."
            )

        await delete_item.click()

        # 5. Confirm in the dialog.
        confirm_button = await self._first_visible(
            [
                page.locator(self.CHAT_DELETE_CONFIRM),
                page.locator("[role='dialog'], [role='alertdialog']").get_by_role(
                    "button", name=re.compile(r"^\s*delete", re.I)
                ),
            ],
            timeout_ms=5000,
        )

        if confirm_button is None:

            raise RuntimeError(
                "Could not confirm deletion of conversation "
                f"{conversation_id}. Check the browser state."
            )

        await confirm_button.click()

        # 6. Verify it disappeared from the sidebar.
        for _ in range(40):

            try:

                if await page.locator(link_selector).count() == 0:

                    print(
                        "[Gemini] Successfully deleted conversation "
                        f"{conversation_id}."
                    )

                    return

            except Exception:
                pass

            await asyncio.sleep(0.5)

        raise RuntimeError(
            "Deletion was requested, but the conversation could not be "
            f"verified as removed from the sidebar: {conversation_id}"
        )

    # --------------------------------------------------
    # Notebook navigation
    # --------------------------------------------------

    async def _open_project_files(
        self,
        project_name=None,
    ):

        self.ensure_running()

        if project_name:

            if str(project_name).startswith("http"):

                await self.page.goto(
                    project_name,
                    wait_until="domcontentloaded",
                )

            else:

                notebook = self.page.locator(
                    self.NOTEBOOK_SELECTOR
                ).filter(
                    has_text=str(project_name)
                ).first

                await notebook.wait_for(
                    state="visible",
                    timeout=10000,
                )

                await notebook.click()

                await self.page.wait_for_timeout(
                    1000
                )

        await self.page.locator(
            self.SOURCES_PANEL_SELECTOR
        ).wait_for(
            state="visible",
            timeout=15000,
        )

        print(
            "[Gemini] Notebook Sources panel opened."
        )

    # --------------------------------------------------
    # Prepare files for upload
    # --------------------------------------------------

    def _prepare_upload_file(
        self,
        file_path: str | Path,
        temp_dir: Path,
    ) -> tuple[Path, bool]:

        """
        Prepare a local file for Gemini Notebook upload.

        Supported extension:
            Original file is uploaded.

        Unsupported extension:
            A temporary copy is created:

                script.py -> script_py.txt

        Returns:
            (prepared_path, is_temporary)
        """

        source = Path(file_path)

        if not source.is_file():

            raise FileNotFoundError(
                f"File does not exist: {source}"
            )

        extension = source.suffix.lower()

        if extension in self.SUPPORTED_FILE_EXTENSIONS:

            return source, False

        temp_dir.mkdir(
            parents=True,
            exist_ok=True,
        )

        extension_name = (
            extension.lstrip(".")
            if extension
            else "file"
        )

        temp_name = (
            f"{source.stem}_{extension_name}.txt"
        )

        temp_path = temp_dir / temp_name

        # Copy the original bytes without modifying the source.
        shutil.copy2(
            source,
            temp_path,
        )

        print(
            f"[Gemini] Unsupported extension: {extension}"
        )

        print(
            f"[Gemini] Temporary upload file: {temp_path.name}"
        )

        return temp_path, True

    # --------------------------------------------------
    # Upload Notebook files
    # --------------------------------------------------

    async def _upload_project_files(
        self,
        items,
    ):

        """
        Upload files to Gemini Notebook Sources.

        Inputs:
            items:
                (remote_name, local_path) pairs.

        Unsupported extensions are uploaded as temporary
        .txt files.

        Temporary files are removed after the upload operation
        finishes, whether successful or unsuccessful.
        """

        self.ensure_running()

        if not items:
            return

        prepared_files = []
        temporary_files = []

        # Use a unique temporary directory for every upload call.
        temp_dir = Path(
            tempfile.mkdtemp(
                prefix="gemini_upload_"
            )
        )

        try:

            # ------------------------------------------
            # Prepare files
            # ------------------------------------------

            for remote_name, local_path in items:

                source = Path(local_path)

                if not source.is_file():

                    raise FileNotFoundError(
                        f"Upload file not found: {source}"
                    )

                prepared_path, is_temporary = (
                    self._prepare_upload_file(
                        source,
                        temp_dir,
                    )
                )

                prepared_files.append(
                    prepared_path
                )

                if is_temporary:

                    temporary_files.append(
                        prepared_path
                    )

            if not prepared_files:
                return

            # ------------------------------------------
            # Open Sources panel
            # ------------------------------------------

            await self.page.locator(
                self.SOURCES_PANEL_SELECTOR
            ).wait_for(
                state="visible",
                timeout=10000,
            )

            # ------------------------------------------
            # Open local upload menu
            # ------------------------------------------

            upload_menu = self.page.locator(
                self.UPLOAD_MENU_SELECTOR
            ).first

            await upload_menu.wait_for(
                state="visible",
                timeout=10000,
            )

            await upload_menu.click()

            upload_local = self.page.locator(
                self.UPLOAD_LOCAL_SELECTOR
            ).first

            await upload_local.wait_for(
                state="visible",
                timeout=5000,
            )

            # ------------------------------------------
            # Trigger file chooser
            # ------------------------------------------

            async with self.page.expect_file_chooser() as chooser_info:

                await self.page.locator(
                    self.UPLOAD_TRIGGER_SELECTOR
                ).click()

            chooser = await chooser_info.value

            await chooser.set_files(
                [str(p) for p in prepared_files]
            )

            print(
                f"[Gemini] Uploaded {len(prepared_files)} file(s)."
            )

            # ------------------------------------------
            # Wait for upload processing
            # ------------------------------------------

            files_area = self.page.locator(
                self.FILES_AREA_SELECTOR
            )

            await files_area.wait_for(
                state="visible",
                timeout=15000,
            )

            # Wait for uploaded names to appear where
            # the UI exposes them.
            expected_names = [
                p.name for p in prepared_files
            ]

            for _ in range(60):

                try:

                    area_text = await files_area.inner_text()

                    if all(
                        name in area_text
                        for name in expected_names
                    ):
                        break

                except Exception:
                    pass

                await asyncio.sleep(1)

            print(
                "[Gemini] Upload operation completed."
            )

        except Exception as exc:

            print(
                f"[Gemini] Upload failed: {exc}"
            )

            raise

        finally:

            # ------------------------------------------
            # Delete temporary files
            # ------------------------------------------

            # This executes after the upload operation
            # completes or raises an exception.
            #
            # Original files are never deleted.

            for temp_file in temporary_files:

                try:

                    temp_file.unlink(
                        missing_ok=True
                    )

                    print(
                        "[Gemini] Deleted temporary file:",
                        temp_file.name,
                    )

                except OSError as exc:

                    print(
                        "[Gemini] Could not delete temporary file:",
                        exc,
                    )

            try:

                shutil.rmtree(
                    temp_dir,
                    ignore_errors=True,
                )

            except Exception:
                pass

    # --------------------------------------------------
    # List Notebook files
    # --------------------------------------------------

    async def _list_project_files(self):

        self.ensure_running()

        files_area = self.page.locator(
            self.FILES_AREA_SELECTOR
        )

        await files_area.wait_for(
            state="visible",
            timeout=10000,
        )

        # The supplied HTML only showed the empty state.
        # This extracts visible text until uploaded-file
        # card markup is available.
        text = await files_area.inner_text()

        return [
            line.strip()
            for line in text.splitlines()
            if line.strip()
        ]

    # --------------------------------------------------
    # Delete attached file
    # --------------------------------------------------

    async def _delete_project_file(
        self,
        name: str,
    ) -> bool:

        """
        Remove an attachment using its mat-basic-chip.

        Based on supplied HTML:

        <mat-basic-chip>
            ...
            <button aria-label="close filename">
        """

        self.ensure_running()

        filename = Path(name).name

        chip = self.page.locator(
            self.ATTACHMENT_CHIP_SELECTOR
        ).filter(
            has=self.page.locator(
                f'button[aria-label="close {filename}"]'
            )
        )

        if await chip.count() == 0:

            print(
                f"[Gemini] Attachment not found: {filename}"
            )

            return False

        delete_button = chip.locator(
            f'button[aria-label="close {filename}"]'
        ).first

        try:

            await delete_button.click()

            await chip.wait_for(
                state="detached",
                timeout=5000,
            )

            print(
                f"[Gemini] Removed attachment: {filename}"
            )

            return True

        except Exception as exc:

            print(
                f"[Gemini] Could not remove {filename}: {exc}"
            )

            return False

    # --------------------------------------------------
    # Close Sources panel
    # --------------------------------------------------

    async def _close_project_files(self):

        close_button = self.page.locator(
            self.CLOSE_SOURCES_SELECTOR
        ).last

        await close_button.click()

        await self.page.locator(
            self.SOURCES_PANEL_SELECTOR
        ).wait_for(
            state="hidden",
            timeout=5000,
        )

    # --------------------------------------------------
    # Stop
    # --------------------------------------------------

    async def stop(self):

        """
        Stop Gemini and Chrome.

        Chrome is terminated only when this class started it.
        """

        try:

            await super().stop()

        finally:

            if self.chrome_process:

                try:

                    self.chrome_process.terminate()

                    self.chrome_process.wait(
                        timeout=5
                    )

                except Exception:

                    try:
                        self.chrome_process.kill()
                    except Exception:
                        pass

                self.chrome_process = None