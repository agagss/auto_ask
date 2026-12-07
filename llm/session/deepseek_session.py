import asyncio
import re
from pathlib import Path

from llm.session.llm_session import ChatSession


class DeepSeekSession(ChatSession):
    """
    Browser bot for chat.deepseek.com, built like ChatGPTSession.

    DeepSeek has no guest mode and no project storage, so:
      - sign-in is required (LOGIN_ALWAYS): use login_to_deepseek=True (persistent
        Chrome profile). The first time, run with headless=False and sign in in the
        window that opens; the profile keeps the sign-in for later runs.
      - SUPPORTS_PROJECT_FILES is False, so sync_project_files() skips.
    Chat URLs look like https://chat.deepseek.com/a/chat/s/<id>.
    """
    BASE_URL = "https://chat.deepseek.com"
    HOST = "chat.deepseek.com"
    LOGIN_ALWAYS = True

    # A chat's address: .../a/chat/s/<id>.
    CHAT_ID_RE = re.compile(r"/chat/s/([^/]+)")
    CHAT_URL_PATH = "/a/chat/s/{id}"

    DEFAULT_DEBUG_PORT = 9225         # its own port: ChatGPT 9222, Claude 9223, Gemini 9224
    PROFILE_DIR_NAME = "playwright-chrome-deepseek"   # can run next to the ChatGPT Chrome

    NEW_TURN_TIMEOUT_SEC = 60          # wait for the sent message to appear
    RESPONSE_TIMEOUT_SEC = 900         # wait for the reply to finish
    STOP_BUTTON_APPEAR_TIMEOUT_MS = 10000   # after sending: wait for the stop button to show up (as Gemini)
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
    SEND_BUTTON_SELECTORS = [SEND_BUTTON_SELECTOR]    # used by ChatSession.submit_prompt
    TOGGLE_SELECTOR = "div.ds-toggle-button"          # "DeepThink", "Search"
    TOGGLE_TRIES = 3                  # the first try and 2 more (as ChatGPT's Think)
    TOGGLE_CHECK_SEC = 5              # per try: wait for the toggle, then for its new state

    # Verified from the message-list HTML. Every message (user or assistant)
    # is one virtual-list item; the reply text is in the main-content block
    # (the thinking block is separate). The first action button is Copy.
    TURN_SELECTOR = "[data-virtual-list-item-key]"
    ANSWER_SELECTOR = ".ds-assistant-message-main-content"
    COPY_BUTTON_SELECTOR = "div[role='button']:has(.ds-cross-fade)"
    # The reply = the first reply after your last message (wait_reply_after_prompt):
    # a list item with an answer block is a reply, any other item is your message.
    USER_MSG_SELECTOR = f"{TURN_SELECTOR}:not(:has({ANSWER_SELECTOR}))"
    REPLY_MSG_SELECTOR = f"{TURN_SELECTOR}:has({ANSWER_SELECTOR})"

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
    MENU_DELETE = re.compile(r"^\s*delete\s*$", re.I)
    CONFIRM_DELETE = re.compile(r"^\s*delete(\s+chat)?\s*$", re.I)

    # DeepSeek has no project/workspace file storage.
    SUPPORTS_PROJECT_FILES = False

    def __init__(
        self,
        headless: bool = False,
        login_to_deepseek: bool = False,
        profile_dir: str | Path | None = None,
        debug_port: int | None = None,
        agent_skill: str | None = None,
        chat_title: str | None = None,
        deep_think: bool | None = None,
        web_search: bool | None = None,
    ):
        """
        Inputs: headless (bool); login_to_deepseek (bool) - use a persistent
        Chrome profile over CDP (needed to stay signed in); profile_dir
        (str|Path|None) - that profile, default ~/.config/playwright-chrome-deepseek;
        debug_port (int|None) - CDP port, None = 9225; agent_skill (str|None);
        chat_title (str|None); deep_think, web_search (bool|None) - turn the
        DeepThink / Search toggles on or off before every prompt; None leaves them
        as they are.
        Output: None (configures the instance).
        """
        super().__init__(
            headless=headless,
            agent_skill=agent_skill,
            chat_title=chat_title,
            login=login_to_deepseek,
            profile_dir=profile_dir,
            debug_port=debug_port,
        )

        self.deep_think = deep_think
        self.web_search = web_search

    # ------------------------------------------------------------------
    # Login
    # ------------------------------------------------------------------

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

    def _composer_hint(self) -> str:
        """
        Inputs: none.
        Output: str - "the browser is on the sign-in page" when it is, else "" (added
        to get_composer's error).
        """
        return "the browser is on the sign-in page" if "sign_in" in self.page.url else ""

    async def _set_toggle(self, label: str, on: bool | None) -> None:
        """
        Inputs: label (str) - toggle text, "DeepThink" or "Search";
        on (bool|None) - wanted state; None = leave it.
        Output: None. Up to TOGGLE_TRIES tries, each: wait up to TOGGLE_CHECK_SEC for
        the toggle, click it when aria-pressed differs, then wait up to
        TOGGLE_CHECK_SEC for aria-pressed to show the wanted state. Problems are
        printed, never raised (the prompt is sent anyway).
        """
        if on is None:
            return
        want = "true" if on else "false"
        state = "on" if on else "off"
        button = self.page.locator(self.TOGGLE_SELECTOR, has_text=label).first
        for attempt in range(1, self.TOGGLE_TRIES + 1):
            self.ensure_running()
            try:
                await button.wait_for(state="visible", timeout=self.TOGGLE_CHECK_SEC * 1000)
                if await button.get_attribute("aria-pressed") == want:
                    if attempt > 1:
                        print(f"[DeepSeek] {label}: {state}")
                    return
                await button.click()
                loop = asyncio.get_running_loop()
                deadline = loop.time() + self.TOGGLE_CHECK_SEC
                while loop.time() < deadline:
                    if await button.get_attribute("aria-pressed") == want:
                        print(f"[DeepSeek] {label}: {state}")
                        return
                    await asyncio.sleep(0.25)
                print(f"[DeepSeek] {label} did not turn {state} "
                      f"(try {attempt}/{self.TOGGLE_TRIES}).")
            except Exception as exc:
                print(f"[DeepSeek] Could not set {label} to {state} "
                      f"(try {attempt}/{self.TOGGLE_TRIES}): {exc}")
        print(f"[DeepSeek] Gave up setting {label} to {state}; sending anyway.")

    async def _button_ready(self, button) -> bool:
        """
        Inputs: button (Locator) - a visible Send button candidate.
        Output: bool - False while it has the ds-button--disabled class (DeepSeek's
        disabled marker, e.g. while attachments upload), else True.
        """
        return "ds-button--disabled" not in (await button.get_attribute("class") or "")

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
        await self.wait_composer_ready(composer)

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

        # Your messages already in the page: none of them is this prompt.
        before = await self.mark_old_prompts()

        async def new_message() -> bool:
            """Inputs: none. Output: bool - the message list changed since the send."""
            sig_now = await self._turn_signature()
            return sig_now is not None and sig_now != sig_before

        # Shared send (ChatSession.submit_prompt): SEND_ATTEMPTS tries, each checked
        # (the composer emptied, else a new message / Stop).
        how = await self.submit_prompt(
            composer, also=[("new message", new_message), ("stop button", self._generating)])
        print(f"[DeepSeek] Prompt sent ({how}).")

        # The reply = the first reply item after your last message (scrolled to the
        # bottom); done = no Stop button AND its Copy button is there.
        try:
            reply, copy = await self.wait_reply_after_prompt(
                prompt_text, before, self.COPY_BUTTON_SELECTOR,
                start_timeout_ms=self.NEW_TURN_TIMEOUT_SEC * 1000,
                timeout_ms=self.RESPONSE_TIMEOUT_SEC * 1000,
                appear_ms=self.STOP_BUTTON_APPEAR_TIMEOUT_MS,
                what="DeepSeek reply")
        except RuntimeError as exc:
            raise RuntimeError(f"Timed out waiting for the DeepSeek reply: {exc}") from exc
        return await self.get_response(reply=reply, copy=copy)

    async def get_response(self, reply=None, copy=None) -> str:
        """
        Inputs: reply, copy (Locator | None) - the reply and its Copy button found by
        send_prompt (wait_reply_after_prompt: already finished).
        Output: str - that reply, copied with its Copy button (copy_with_button;
        keeps the markdown, e.g. code fences); falls back to the reply's page text
        if the copy stays empty. Without `reply` (called on its own): the LAST
        message item that is a reply block, waited for (wait_reply_done) until no
        Stop button is visible AND its Copy button is there. Raises RuntimeError
        after RESPONSE_TIMEOUT_SEC.
        """
        self.ensure_running()

        if reply is not None:
            await self.refresh_reply_marks()  # the marks again, in case of a redraw
            answer = reply.locator(self.ANSWER_SELECTOR).first
            copy_button = copy
        else:
            # Lazy locators: they re-resolve to the newest item on every use. Only a
            # reply item counts (it holds the answer block), never your own message.
            turn = (self.page.locator(self.TURN_SELECTOR).last
                    .filter(has=self.page.locator(self.ANSWER_SELECTOR)))
            answer = turn.locator(self.ANSWER_SELECTOR).first
            copy_button = turn.locator(self.COPY_BUTTON_SELECTOR).first

            # Done = no Stop button AND the reply's Copy button is there.
            try:
                await self.wait_reply_done(copy_button, self.RESPONSE_TIMEOUT_SEC * 1000,
                                           what="DeepSeek reply")
            except RuntimeError as exc:
                raise RuntimeError(
                    f"Timed out waiting for the DeepSeek reply: {exc}") from exc

        text = await self.copy_with_button(copy_button, "reply")
        if text:
            return text
        print("[DeepSeek] Clipboard stayed empty; reading the page text.")

        # Page text loses markdown such as code fences.
        return (await answer.inner_text()).strip()

    # ------------------------------------------------------------------
    # Chats: delete
    # ------------------------------------------------------------------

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

        chat_id = self._current_chat_id()
        print(f"[DeepSeek] Preparing to delete chat {chat_id}.")

        link_selector = f"a[href*='/chat/s/{chat_id}']"
        row = page.locator(link_selector).first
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

        await self._wait_link_gone(link_selector, chat_id)
