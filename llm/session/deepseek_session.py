import asyncio
import json
import re
import subprocess
from pathlib import Path

from playwright.async_api import async_playwright

from llm.session.llm_session import ChatSession


class DeepSeekSession(ChatSession):
    """
    Browser bot for chat.deepseek.com, built like ChatGPTSession.

    DeepSeek has no guest mode and no project storage, so:
      - sign-in is required: use login_to_deepseek=True (persistent Chrome
        profile). The first time, run with headless=False and sign in in the
        window that opens; the profile keeps the sign-in for later runs.
      - SUPPORTS_PROJECT_FILES is False, so sync_project_files() skips.
    Chat URLs look like https://chat.deepseek.com/a/chat/s/<id>.
    """
    BASE_URL = "https://chat.deepseek.com"
    CHAT_URL_RE = re.compile(r"/chat/s/([^/?#]+)")

    COMPOSER_READY_TIMEOUT_SEC = 60    # wait for the composer before sending
    NEW_TURN_TIMEOUT_SEC = 60          # wait for the sent message to appear
    RESPONSE_TIMEOUT_SEC = 900         # wait for the reply to finish
    STOP_BUTTON_APPEAR_TIMEOUT_MS = 10000   # after sending: wait for the stop button to show up (as Gemini)
    TEXT_STABLE_CHECKS = 4             # identical reads (0.5 s apart) = reply done
    # login wait: ChatSession._wait_for_login (LOGIN_WAIT_SEC = 300, checked every 1 s)

    # Verified from the composer HTML.
    COMPOSER_SELECTORS = [
        "textarea[placeholder='Message DeepSeek']",
        "textarea[name='search']",
        "textarea.ds-scroll-area",
    ]
    # The round composer button while it is Send (not Stop: Stop has the square icon,
    # see STOP_BUTTON_SELECTORS), so a send click can never stop a running reply.
    SEND_BUTTON_SELECTOR = ("div[role='button'].ds-button--primary.ds-button--circle"
                            ":not(:has(svg path[d^='M2 4.88']))")
    TOGGLE_SELECTOR = "div.ds-toggle-button"          # "DeepThink", "Search"

    # Verified from the message-list HTML. Every message (user or assistant)
    # is one virtual-list item; the reply text is in the main-content block
    # (the thinking block is separate). The first action button is Copy.
    TURN_SELECTOR = "[data-virtual-list-item-key]"
    ANSWER_SELECTOR = ".ds-assistant-message-main-content"
    COPY_BUTTON_SELECTOR = "div[role='button']:has(.ds-cross-fade)"

    # Verified from the button HTML. While a reply is written, the composer's round
    # button turns into Stop: same classes as Send, but its icon is a rounded SQUARE
    # (path starting "M2 4.88"); Send shows an ARROW (path starting "M8.3125") and is
    # ds-button--disabled when finished with an empty composer. So the square icon
    # alone tells Stop from Send. Used by the base _generating / wait_not_generating.
    STOP_ICON_PATH = "M2 4.88"
    STOP_BUTTON_SELECTORS = [
        f"div[role='button'].ds-button--circle:not(.ds-button--disabled)"
        f":has(svg path[d^='{STOP_ICON_PATH}'])",
    ]

    # TODO: unverified (the sidebar and its menus were not in the HTML).
    SIDEBAR_CHAT_LINK = "a[href*='/chat/s/']"
    MENU_DELETE = re.compile(r"^\s*delete\s*$", re.I)
    CONFIRM_DELETE = re.compile(r"^\s*delete(\s+chat)?\s*$", re.I)

    # DeepSeek has no project/workspace file storage.
    SUPPORTS_PROJECT_FILES = False

    def __init__(
        self,
        headless: bool = False,
        login_to_deepseek: bool = False,
        profile_dir: str | Path | None = None,
        debug_port: int = 9224,
        agent_skill: str | None = None,
        chat_title: str | None = None,
        deep_think: bool | None = None,
        web_search: bool | None = None,
    ):
        """
        Inputs: headless (bool); login_to_deepseek (bool) - use a persistent
        Chrome profile over CDP (needed to stay signed in); profile_dir
        (str|Path|None) - that profile, default ~/.config/playwright-chrome-deepseek
        (its own folder, so it can run next to the ChatGPT Chrome);
        debug_port (int) - CDP port, default 9224 (ChatGPT uses 9222);
        agent_skill (str|None); chat_title (str|None);
        deep_think, web_search (bool|None) - turn the DeepThink / Search
        toggles on or off before every prompt; None leaves them as they are.
        Output: None (configures the instance).
        """
        super().__init__(
            headless=headless,
            agent_skill=agent_skill,
            chat_title=chat_title,
        )

        self.login_to_deepseek = login_to_deepseek
        self.profile_dir = (
            Path(profile_dir)
            if profile_dir
            else Path.home() / ".config" / "playwright-chrome-deepseek"
        )
        self.debug_port = debug_port
        self.chrome_process = None

        self.deep_think = deep_think
        self.web_search = web_search

    # ------------------------------------------------------------------
    # Browser start / login
    # ------------------------------------------------------------------

    async def _initialize_provider(self):
        """
        Inputs: none.
        Output: None. Starts Playwright (persistent Chrome over CDP when
        login_to_deepseek, else a fresh browser; both honour self.headless),
        opens DeepSeek and waits until it is signed in (see _wait_for_login).
        """
        await self.open_browser(
            login=self.login_to_deepseek,
            host="chat.deepseek.com",
            tag="DeepSeek",
        )

        print("[DeepSeek] Navigating to DeepSeek...")
        await self.page.goto(self.BASE_URL, wait_until="domcontentloaded")

        await self._wait_for_login()
        print("[DeepSeek] Session active.")

    async def is_logged_in(self) -> bool:
        """
        Inputs: none.
        Output: bool - False on the sign-in page, True when the composer is
        visible, False otherwise (e.g. the page is still loading).
        """
        self.ensure_running()

        if "sign_in" in self.page.url or "/login" in self.page.url:
            return False

        for selector in self.COMPOSER_SELECTORS:
            try:
                locator = self.page.locator(selector).first
                if await locator.count() and await locator.is_visible():
                    return True
            except Exception:
                pass
        return False

    # ------------------------------------------------------------------
    # Composer / toggles
    # ------------------------------------------------------------------

    async def get_composer(self):
        """
        Inputs: none.
        Output: Locator - the visible "Message DeepSeek" textarea. Raises
        RuntimeError if none appears (mentions the sign-in page if that is
        where the browser is).
        """
        self.ensure_running()

        last_error = None
        for selector in self.COMPOSER_SELECTORS:
            try:
                locator = self.page.locator(selector).first
                await locator.wait_for(state="visible", timeout=5000)
                return locator
            except Exception as exc:
                last_error = exc

        hint = " (the browser is on the sign-in page)" if "sign_in" in self.page.url else ""
        raise RuntimeError(
            f"DeepSeek composer not found{hint}. "
            f"Current URL: {self.page.url}. Last error: {last_error}"
        )

    async def _set_toggle(self, label: str, on: bool | None) -> None:
        """
        Inputs: label (str) - toggle text, "DeepThink" or "Search";
        on (bool|None) - wanted state; None = leave it.
        Output: None. Clicks the toggle when aria-pressed differs. Problems
        are printed, never raised.
        """
        if on is None:
            return
        button = self.page.locator(self.TOGGLE_SELECTOR, has_text=label).first
        try:
            await button.wait_for(state="visible", timeout=5000)
            pressed = await button.get_attribute("aria-pressed") == "true"
            if pressed != on:
                await button.click()
                await self.page.wait_for_timeout(300)
                print(f"[DeepSeek] {label}: {'on' if on else 'off'}")
        except Exception as exc:
            print(f"[DeepSeek] Could not set {label} to {on}: {exc}")

    async def _click_send(self, composer) -> None:
        """
        Inputs: composer (Locator) - the filled textarea.
        Output: None. Clicks the send button once it is enabled (up to 30 s,
        e.g. while attachments upload), else presses Enter in the composer.
        """
        button = self.page.locator(self.SEND_BUTTON_SELECTOR).first
        for _ in range(120):
            try:
                classes = await button.get_attribute("class") or ""
                if await button.is_visible() and "ds-button--disabled" not in classes:
                    await button.click()
                    return
            except Exception:
                pass
            await asyncio.sleep(0.25)
        await composer.press("Enter")

    # ------------------------------------------------------------------
    # Prompt / response
    # ------------------------------------------------------------------

    async def _turn_signature(self):
        """
        Inputs: none.
        Output: tuple (count, last_key) of the message items on the page,
        (0, None) when there are none, or None if the page cannot be read.
        A new message (the prompt just sent) changes last_key.
        """
        try:
            turns = self.page.locator(self.TURN_SELECTOR)
            n = await turns.count()
            if n == 0:
                return (0, None)
            return (n, await turns.last.get_attribute("data-virtual-list-item-key"))
        except Exception:
            return None

    async def send_prompt(self, prompt_text: str) -> str:
        """
        Inputs: prompt_text (str).
        Output: str - DeepSeek's reply (markdown from the Copy button).
        Waits for the composer and for any running generation to end, applies
        the DeepThink/Search settings, fills the prompt, honours the pause
        hotkeys, sends, checks that the message appeared, then (as Gemini) gives
        the stop button up to STOP_BUTTON_APPEAR_TIMEOUT_MS to show up and waits
        for it to go away, then reads the reply (get_response).
        """
        self.ensure_running()

        composer = await self.get_composer()
        for _ in range(self.COMPOSER_READY_TIMEOUT_SEC):
            try:
                if await composer.is_visible() and await composer.is_editable():
                    break
            except Exception:
                pass
            await asyncio.sleep(1)
        else:
            raise RuntimeError("DeepSeek composer did not become ready for the next prompt.")

        # The composer is editable even while a reply is written: wait for any
        # running generation to end before filling.
        await self.wait_not_generating(self.RESPONSE_TIMEOUT_SEC * 1000)

        await self._set_toggle("DeepThink", self.deep_think)
        await self._set_toggle("Search", self.web_search)

        print("[DeepSeek] Prompt length:", len(prompt_text))
        sig_before = await self._turn_signature()

        composer = await self._insert_prompt(composer, prompt_text)
        print("[DeepSeek] Prompt filled.")

        await self.pause_before_next_send(composer)

        await self._click_send(composer)
        print("[DeepSeek] Prompt submitted.")

        for _ in range(self.NEW_TURN_TIMEOUT_SEC * 2):
            sig_now = await self._turn_signature()
            if sig_now is not None and sig_now != sig_before:
                break
            await asyncio.sleep(0.5)
        else:
            raise RuntimeError("DeepSeek prompt was not sent (no new message appeared).")

        await self.wait_not_generating(self.RESPONSE_TIMEOUT_SEC * 1000,
                                       appear_ms=self.STOP_BUTTON_APPEAR_TIMEOUT_MS)
        return await self.get_response()

    async def get_response(self) -> str:
        """
        Inputs: none.
        Output: str - the latest reply. Waits until no stop button is visible,
        then until the LAST message item is a reply whose action row (Copy
        button) is visible and whose text has not changed for
        TEXT_STABLE_CHECKS reads, then copies it with the Copy button (keeps
        the markdown, e.g. code fences). Falls back to the reply's page text if
        the clipboard stays empty. Raises RuntimeError after
        RESPONSE_TIMEOUT_SEC.
        """
        self.ensure_running()

        await self.wait_not_generating(self.RESPONSE_TIMEOUT_SEC * 1000)

        # Lazy locators: they re-resolve to the newest item on every use.
        turn = self.page.locator(self.TURN_SELECTOR).last
        answer = turn.locator(self.ANSWER_SELECTOR).first
        copy_button = turn.locator(self.COPY_BUTTON_SELECTOR).first

        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.RESPONSE_TIMEOUT_SEC
        prev, stable = None, 0
        while True:
            try:
                # The reply's text is no longer read while waiting (only the stability
                # check used it): count > 0 just says the reply block exists.
                # text = await answer.inner_text() if await answer.count() else None
                text = await answer.count()
                done = (bool(text) and await copy_button.is_visible()
                        and not await self._generating())
            except Exception:
                text, done = None, False

            # Text-stability check commented out: a visible Copy button with no stop
            # button already means the reply is finished.
            # stable = stable + 1 if done and text == prev else 0
            # prev = text
            # if stable >= self.TEXT_STABLE_CHECKS:
            #     break
            if done:
                break
            if loop.time() > deadline:
                raise RuntimeError("Timed out waiting for the DeepSeek reply to finish.")
            await asyncio.sleep(0.5)

        try:
            await self.page.context.grant_permissions(["clipboard-read", "clipboard-write"])
            await self.page.evaluate("navigator.clipboard.writeText('')")
            await self.settle_before_copy("reply")
            await copy_button.click(force=True)
            for _ in range(50):
                clip = await self.page.evaluate("navigator.clipboard.readText()")
                if clip.strip():
                    return clip.strip()
                await asyncio.sleep(0.1)
            print("[DeepSeek] Clipboard stayed empty; reading the page text.")
        except Exception as exc:
            print(f"[DeepSeek] Copy failed ({exc}); reading the page text.")

        # Page text loses markdown such as code fences.
        return (await answer.inner_text()).strip()

    # ------------------------------------------------------------------
    # Chats: find / resume / save / delete
    # ------------------------------------------------------------------

    @classmethod
    def _chat_id_from_url(cls, url: str) -> str | None:
        """
        Inputs: url (str).
        Output: str|None - the chat id from .../chat/s/<id>, or None.
        """
        match = cls.CHAT_URL_RE.search(url or "")
        return match.group(1) if match else None

    async def ensure_chat(self, chat_title: str) -> bool:
        """
        Inputs: chat_title (str).
        Output: bool - always True. Opens the sidebar chat whose text equals
        chat_title, else stays in the current (new) chat. Sidebar selector
        is unverified.
        """
        self.ensure_running()

        if not await self.is_logged_in():
            return True

        print(f"[DeepSeek] Looking for chat: '{chat_title}'")
        links = self.page.locator(self.SIDEBAR_CHAT_LINK)
        for i in range(await links.count()):
            candidate = links.nth(i)
            try:
                if (await candidate.inner_text()).strip() == chat_title \
                        and await candidate.is_visible():
                    print(f"[DeepSeek] Resuming chat: '{chat_title}'")
                    await candidate.click()
                    await self.page.wait_for_timeout(1000)
                    return True
            except Exception:
                continue

        print(f"[DeepSeek] Chat '{chat_title}' not found. Using the current new chat.")
        return True

    async def _resume_chat(self, chat_title: str) -> bool:
        """
        Inputs: chat_title (str).
        Output: bool - True if log/<chat_title>/meta.json holds a chat id and
        the page ended up on that chat; False otherwise (never raises).
        """
        self.ensure_running()

        meta_file = Path("log") / chat_title / "meta.json"
        if not meta_file.exists():
            print(f"[DeepSeek] No saved chat found for '{chat_title}'.")
            return False

        try:
            urlid = json.loads(meta_file.read_text(encoding="utf-8")).get("urlid")
            if not urlid:
                print(f"[DeepSeek] No conversation ID found for '{chat_title}'.")
                return False

            url = f"{self.BASE_URL}/a/chat/s/{urlid}"
            print(f"[DeepSeek] Resuming chat '{chat_title}': {url}")
            await self.page.goto(url, wait_until="domcontentloaded")
            # Give a deleted chat time to redirect away (see CHECK_REDIRECT_TIMEOUT_MS).
            await self.page.wait_for_timeout(self.CHECK_REDIRECT_TIMEOUT_MS)

            if self._chat_id_from_url(self.page.url) == urlid:
                print(f"[DeepSeek] Chat '{chat_title}' resumed.")
                return True

            print(f"[DeepSeek] Saved chat '{chat_title}' is no longer valid.")
            return False

        except Exception as exc:
            print(f"[DeepSeek] Could not resume chat '{chat_title}': {exc}")
            return False

    async def _save_chat_token(self, chat_title: str) -> bool:
        """
        Inputs: chat_title (str).
        Output: bool - True if the current chat id was written to
        log/<chat_title>/meta.json as "urlid" (other keys are kept).
        """
        self.ensure_running()

        urlid = self._chat_id_from_url(self.page.url)
        if not urlid:
            print("[DeepSeek] No conversation ID in current URL.")
            return False

        meta_dir = Path("log") / chat_title
        meta_file = meta_dir / "meta.json"
        try:
            meta_dir.mkdir(parents=True, exist_ok=True)
            meta = {}
            if meta_file.exists():
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    pass
            meta["urlid"] = urlid
            meta_file.write_text(json.dumps(meta, indent=4), encoding="utf-8")
            print(f"[DeepSeek] Saved chat '{chat_title}' with ID '{urlid}'.")
            return True
        except OSError as exc:
            print(f"[DeepSeek] Could not save chat token: {exc}")
            return False

    async def delete_current_chat_from_recents(self) -> None:
        """
        Inputs: none.
        Output: None on success. Deletes the open chat via its sidebar menu
        (hover the row -> its "..." button -> Delete -> confirm) and checks
        that the row is gone. Raises RuntimeError at the step that fails.
        The sidebar/menu/dialog selectors are unverified guesses.
        """
        self.ensure_running()
        page = self.page

        chat_id = self._chat_id_from_url(page.url)
        if not chat_id:
            raise RuntimeError(
                f"Cannot delete: the current URL is not a DeepSeek chat URL: {page.url}"
            )
        print(f"[DeepSeek] Preparing to delete chat {chat_id}.")

        row = page.locator(f"a[href*='/chat/s/{chat_id}']").first
        try:
            await row.wait_for(state="visible", timeout=10000)
        except Exception as exc:
            raise RuntimeError(f"Chat {chat_id} was not found in the sidebar.") from exc

        try:
            await row.hover()
            more = row.locator("div[role='button']").last
            await more.wait_for(state="visible", timeout=5000)
            await more.click()
        except Exception as exc:
            raise RuntimeError(f"Could not open the menu of chat {chat_id}.") from exc

        try:
            delete_item = page.get_by_role("menuitem", name=self.MENU_DELETE).or_(
                page.get_by_text(self.MENU_DELETE)
            ).last
            await delete_item.wait_for(state="visible", timeout=5000)
            await delete_item.click()
        except Exception as exc:
            raise RuntimeError("Could not click Delete in the chat menu.") from exc

        try:
            dialog = page.locator("[role='dialog'], [role='alertdialog']").last
            try:
                await dialog.wait_for(state="visible", timeout=5000)
                scope = dialog
            except Exception:
                scope = page
            # The red confirm button (ds-button--error), else by its text.
            confirm = scope.locator("[role='button'].ds-button--error").or_(
                scope.get_by_role("button", name=self.CONFIRM_DELETE)).last
        
            await confirm.wait_for(state="visible", timeout=5000)
            await confirm.click()
        except Exception as exc:
            raise RuntimeError(
                f"Could not confirm deleting chat {chat_id}. Cause: {exc}"
            ) from exc

        for _ in range(40):
            try:
                if await page.locator(f"a[href*='/chat/s/{chat_id}']").count() == 0:
                    print(f"[DeepSeek] Deleted chat {chat_id}.")
                    return
            except Exception:
                pass
            await asyncio.sleep(0.5)

        raise RuntimeError(
            f"Delete was requested, but chat {chat_id} is still in the sidebar."
        )

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------

    async def stop(self):
        """
        Inputs: none.
        Output: None. Closes the browser (base class) and the Chrome process.
        """
        await super().stop()

        if self.chrome_process:
            try:
                self.chrome_process.terminate()
            except Exception:
                pass
            self.chrome_process = None
